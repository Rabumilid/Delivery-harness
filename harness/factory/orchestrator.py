"""Factory orchestrator: a durable, linear state machine per order (FACTORY_DESIGN section 9).

    new_product: discovering -> molding -> planning -> examining -> building <-> gating -> deploying
    change:                     molding -> planning -> examining -> building <-> gating -> deploying

State lives in SQLite (factory_orders), written after every stage, so a restart resumes where it
stopped. Every stage run writes a ledger row. Each stage gets a real-time budget: its share of the
usable window left (build deadline minus a 25 % margin), capped by max_s. Build <-> gate repeats up
to max_build_iterations. When time, budget or a stage runs out, the FALLBACK RELEASE ships the best
version that passed every safety/money check, else the kernel's safe pack. The run never expires
unreleased.

Stages are async callables `stage(ctx) -> StageResult`, registered by name (S5 adds the agents).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import yaml

from harness import config, events
from harness.factory import db, ledger

CONFIG_PATH = config.ROOT / "config" / "factory.yaml"
FINAL = ("live", "failed")
# order_status may only report the contract's states; the factory stage goes in `stage`.
CONTRACT_STATE = {"queued": "queued", "discovering": "discovering", "molding": "building",
                  "planning": "building", "examining": "building", "building": "building",
                  "gating": "testing", "deploying": "deploying", "live": "live", "failed": "failed"}


@dataclass
class StageResult:
    outcome: str = "ok"                  # ok | failed
    outputs: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    commit_sha: str | None = None


@dataclass
class StageCtx:
    order: dict[str, Any]
    stage: str
    workdir: Path
    artifacts: dict[str, Any]
    deadline: float                      # wall-clock seconds (time.time())
    iteration: int
    ledger_id: str
    feedback: dict[str, Any] = field(default_factory=dict)   # gate -> builder: rule ids + pass/fail

    @property
    def order_id(self) -> str:
        return self.order["order_id"]

    @property
    def product_id(self) -> str:
        return self.order["product_id"]

    def left(self, clock: Callable[[], float] = time.time) -> float:
        return max(0.0, self.deadline - clock())


Stage = Callable[[StageCtx], Awaitable[StageResult]]


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return yaml.safe_load(Path(path).read_text())


def _h(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _row(order_id: str) -> dict[str, Any] | None:
    r = db.query_one("SELECT * FROM factory_orders WHERE order_id=?", (order_id,))
    if not r:
        return None
    d = dict(r)
    for k in ("artifacts", "candidates", "done_hashes"):
        d[k] = json.loads(d[k] or ("[]" if k == "candidates" else "{}"))
    return d


def _save(row: dict[str, Any]) -> None:
    row["updated"] = time.time()
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO factory_orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (row["order_id"], row["product_id"], row["kind"], row["state"], row["stage_index"],
                   row["iteration"], json.dumps(row["artifacts"], default=str),
                   json.dumps(row["candidates"], default=str), json.dumps(row["done_hashes"]),
                   row["started"], row["build_deadline"], row["release_deadline"], row["updated"],
                   row.get("note", "")[:2000], row.get("release_version")))


def order_row(order_id: str) -> dict[str, Any] | None:
    return _row(order_id)


def _parse_ts(v: Any) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def windows(order: dict[str, Any], started: float, *, real_limit_s: float | None, margin: float,
            now: float, default_s: float = 3600.0) -> tuple[float, float]:
    """(build_deadline, release_deadline) in wall seconds: the earliest of world.expires_at and
    started + view real_limit_s (default 1 h); the release deadline keeps `margin` of the window."""
    cands = []
    exp = _parse_ts((order.get("world") or {}).get("expires_at"))
    if exp and exp > now:
        cands.append(exp)
    if real_limit_s:
        cands.append(started + float(real_limit_s))
    build = min(cands) if cands else started + default_s
    return build, started + (build - started) * (1.0 - margin)


class Orchestrator:
    def __init__(self, stages: dict[str, Stage], *, cfg: dict[str, Any] | None = None,
                 workroot: Path | None = None, clock: Callable[[], float] = time.time,
                 deploy: Callable[..., Awaitable[Any]] | None = None,
                 safe_pack: Callable[[StageCtx], Path] | None = None,
                 budget_stop: Callable[[], bool] | None = None,
                 status: Callable[..., None] | None = None,
                 after_stage: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None):
        self.stages = stages
        self.cfg = cfg or load_config()
        self.workroot = Path(workroot or config.VAR_DIR / "factory")
        self.clock = clock
        self.deploy_fn = deploy
        self.safe_pack_fn = safe_pack
        self.budget_stop = budget_stop or (lambda: False)
        self.status_fn = status
        self.after_stage = after_stage   # e.g. reconcile paid spend with the gateway
        self._sem = asyncio.Semaphore(int(self.cfg.get("concurrency", 2)))

    # bookkeeping ---------------------------------------------------------------------------
    def plan_for(self, kind: str) -> list[str]:
        return list(self.cfg["change"] if kind == "change" else self.cfg["new_product"])

    def _status(self, row: dict[str, Any], stage: str = "", note: str = "") -> None:
        row["note"] = note or row.get("note", "")
        _save(row)
        events.log("factory.state", order_id=row["order_id"], state=row["state"], stage=stage,
                   iteration=row["iteration"], note=row["note"][:300])
        if self.status_fn:
            try:
                fields = {"state": CONTRACT_STATE.get(row["state"], "building"),
                          "stage": stage or row["state"], "note": row["note"][:2000]}
                if row.get("release_version"):
                    fields["release"] = row["release_version"]
                self.status_fn(row["order_id"], **fields)
            except Exception as e:   # order_status bookkeeping must never stop a build
                events.log("factory.status_error", order_id=row["order_id"], error=repr(e)[:200])

    def _new_row(self, order: dict[str, Any]) -> dict[str, Any]:
        now = self.clock()
        build, release = windows(order, now, real_limit_s=None,
                                 margin=float(self.cfg.get("release_margin", 0.25)), now=now)
        return {"order_id": order["order_id"], "product_id": order["product_id"],
                "kind": order.get("kind") or "new_product", "state": "queued", "stage_index": 0,
                "iteration": 0, "artifacts": {}, "candidates": [], "done_hashes": {},
                "started": now, "build_deadline": build, "release_deadline": release,
                "note": "", "release_version": None}

    def set_real_limit(self, row: dict[str, Any], order: dict[str, Any], real_limit_s: float) -> None:
        """Discovery learned the phase's real-time limit from view: tighten the windows."""
        build, release = windows(order, row["started"], real_limit_s=real_limit_s,
                                 margin=float(self.cfg.get("release_margin", 0.25)), now=self.clock())
        if build < row["build_deadline"]:
            row["build_deadline"], row["release_deadline"] = build, release
            _save(row)

    def stage_budget(self, row: dict[str, Any], plan: list[str], idx: int) -> float:
        left = row["release_deadline"] - self.clock()
        specs = self.cfg["stages"]
        shares = [float(specs.get(s, {}).get("share", 0.1)) for s in plan[idx:]]
        mine = shares[0] / (sum(shares) or 1.0)
        cap = float(specs.get(plan[idx], {}).get("max_s", 600))
        return max(0.0, min(cap, left * mine))

    # main loop -----------------------------------------------------------------------------
    async def run_order(self, order: dict[str, Any]) -> dict[str, Any]:
        async with self._sem:
            return await self._run(order)

    async def _run(self, order: dict[str, Any]) -> dict[str, Any]:
        row = _row(order["order_id"]) or self._new_row(order)
        if row["state"] in FINAL:
            return row
        plan = self.plan_for(row["kind"])
        workdir = self.workroot / row["product_id"] / row["order_id"]
        workdir.mkdir(parents=True, exist_ok=True)
        max_iter = int(self.cfg.get("max_build_iterations", 3))
        while row["stage_index"] < len(plan):
            stage = plan[row["stage_index"]]
            if self.clock() >= row["release_deadline"]:
                return await self._fallback(order, row, workdir, f"build window used up before {stage}")
            if stage in self.cfg.get("model_stages", []) and self.budget_stop():
                return await self._fallback(order, row, workdir, f"model budget stopped before {stage}")
            fn = self.stages.get(stage)
            if fn is None:
                return await self._fallback(order, row, workdir, f"stage {stage} is not available")
            row["state"] = stage
            budget = self.stage_budget(row, plan, row["stage_index"])
            feedback = row["artifacts"].get("gate_feedback", {}) if stage == "building" else {}
            in_hash = _h({"stage": stage, "artifacts": {k: v for k, v in row["artifacts"].items()
                                                        if not k.startswith("out:" + stage)},
                          "iteration": row["iteration"], "feedback": feedback})
            if row["done_hashes"].get(stage) == in_hash and f"out:{stage}" in row["artifacts"]:
                sid = ledger.start(stage, run_id=order.get("run_id") or "", product_id=row["product_id"],
                                   order_id=row["order_id"], harness="code", input_hash=in_hash)
                ledger.finish(sid, "skipped")
                row["stage_index"] += 1
                self._status(row, stage, f"{stage}: inputs unchanged, skipped")
                continue
            self._status(row, stage, f"{stage} started (budget {int(budget)} s)")
            sid = ledger.start(stage, run_id=order.get("run_id") or "", product_id=row["product_id"],
                               order_id=row["order_id"], input_hash=in_hash,
                               harness="model" if stage in self.cfg.get("model_stages", []) else "code")
            ctx = StageCtx(order, stage, workdir, row["artifacts"], self.clock() + budget,
                           row["iteration"], sid, feedback)
            try:
                res = await asyncio.wait_for(fn(ctx), timeout=max(0.01, budget))
            except asyncio.TimeoutError:
                res = StageResult("timeout", note=f"{stage} ran out of its {int(budget)} s budget")
            except Exception as e:
                res = StageResult("failed", note=f"{stage} error: {type(e).__name__}: {e}"[:500])
                events.log("factory.stage_error", order_id=row["order_id"], stage=stage,
                           error=res.note)
            ledger.finish(sid, res.outcome, commit_sha=res.commit_sha)
            if self.after_stage:
                try:
                    await asyncio.wait_for(self.after_stage(stage, {
                        "run_id": order.get("run_id") or "", "product_id": row["product_id"],
                        "order_id": row["order_id"]}), timeout=15)
                except Exception as e:   # bookkeeping must never fail a stage
                    events.log("factory.after_stage_failed", stage=stage,
                               error=f"{type(e).__name__}: {e}"[:300])
            row["artifacts"].update(ctx.artifacts)            # stages may record partial outputs
            row["artifacts"].update(res.outputs)
            if res.outcome == "timeout":
                policy = self.cfg["stages"].get(stage, {}).get("on_timeout", "fallback")
                if policy == "continue":
                    row["stage_index"] += 1
                    self._status(row, stage, res.note + "; continuing with what it produced")
                    continue
                if policy == "fail":
                    return self._fail(row, stage, res.note)
                return await self._fallback(order, row, workdir, res.note)
            if res.outcome != "ok":
                if stage == "deploying":
                    return self._fail(row, stage, res.note)
                return await self._fallback(order, row, workdir, res.note or f"{stage} failed")
            row["artifacts"][f"out:{stage}"] = True
            row["done_hashes"][stage] = in_hash
            if stage == "discovering" and res.outputs.get("real_limit_s"):
                self.set_real_limit(row, order, float(res.outputs["real_limit_s"]))
            if stage == "gating":
                verdict = res.outputs.get("verdict")
                cand = {"version": res.outputs.get("version"), "pack_dir": res.outputs.get("pack_dir"),
                        "safe_ok": bool(res.outputs.get("safe_ok")),
                        "kernel_ok": bool(res.outputs.get("kernel_ok")),
                        "overall": float(res.outputs.get("overall") or 0.0),
                        "baseline": res.outputs.get("baseline"),
                        "pass_rate": float(res.outputs.get("pass_rate") or 0.0),
                        "iteration": row["iteration"]}
                row["candidates"].append(cand)
                if verdict != "pass" and not res.outputs.get("functional_n", 1):
                    # nothing functional to rebuild against: iterating cannot help
                    return await self._fallback(order, row, workdir,
                                                "no functional holdout checks (examiner wrote none); "
                                                "releasing the best version that passed every safety check")
                if verdict != "pass":
                    row["iteration"] += 1
                    row["artifacts"]["gate_feedback"] = {"failed_rules": res.outputs.get("failed_rules", []),
                                                         "iteration": row["iteration"]}
                    row["artifacts"].pop("out:building", None)
                    row["artifacts"].pop("out:gating", None)
                    if row["iteration"] >= max_iter:
                        return await self._fallback(order, row, workdir,
                                                    f"gate not green after {max_iter} builds")
                    row["stage_index"] = plan.index("building")
                    self._status(row, stage, f"gate failed {len(res.outputs.get('failed_rules', []))} "
                                             f"rule(s); rebuild {row['iteration'] + 1}")
                    continue
                row["artifacts"]["release_pack"] = cand
            if stage == "deploying":
                row["state"] = "live"
                row["release_version"] = res.outputs.get("version") or row["artifacts"].get(
                    "release_pack", {}).get("version")
                row["stage_index"] = len(plan)
                self._status(row, stage, res.note or f"version {row['release_version']} live")
                return row
            row["stage_index"] += 1
            self._status(row, stage, res.note or f"{stage} done")
        return row

    # endings -------------------------------------------------------------------------------
    def _fail(self, row: dict[str, Any], stage: str, note: str) -> dict[str, Any]:
        row["state"] = "failed"
        self._status(row, stage, note)
        events.log("factory.failed", order_id=row["order_id"], stage=stage, note=note[:300],
                   level="ERROR")
        return row

    async def _fallback(self, order: dict[str, Any], row: dict[str, Any], workdir: Path,
                        reason: str) -> dict[str, Any]:
        # D80 (owner decision): the highest-scoring generated version whose gate runs kept every kernel
        # guarantee; else the best one that passed every examiner safety check; else the safe pack
        # ... and only when it beats the safe pack on the same checks (unmeasured bar: not eligible)
        held = [c for c in row["candidates"] if c.get("kernel_ok") and c.get("pack_dir")
                and c.get("baseline") is not None and c.get("overall", 0.0) > float(c["baseline"])]
        held.sort(key=lambda c: (c.get("overall", 0.0), c.get("safe_ok", False), c["pass_rate"], c["iteration"]))
        safe = [c for c in row["candidates"] if c.get("safe_ok") and c.get("pack_dir")]
        safe.sort(key=lambda c: (c["pass_rate"], c["iteration"]))
        sid = ledger.start("fallback_release", run_id=order.get("run_id") or "",
                           product_id=row["product_id"], order_id=row["order_id"], harness="code",
                           routing_reason=reason[:200])
        if held:
            pick = held[-1]
            kind = (f"best generated version ({pick.get('overall', 0.0):.0%} of checks, "
                    f"{'all' if pick.get('safe_ok') else 'not all'} safety checks, kernel guards held)")
        elif safe:
            pick, kind = safe[-1], "best safe version"
        else:
            if self.safe_pack_fn is None:
                ledger.finish(sid, "failed")
                return self._fail(row, "fallback", f"{reason}; no safe version and no safe pack")
            try:
                ctx = StageCtx(order, "fallback", workdir, row["artifacts"], row["build_deadline"],
                               row["iteration"], sid)
                pdir = self.safe_pack_fn(ctx)
            except Exception as e:
                ledger.finish(sid, "failed")
                return self._fail(row, "fallback", f"{reason}; safe pack failed: {e}"[:500])
            pick, kind = {"version": None, "pack_dir": str(pdir)}, "kernel safe pack"
        version = pick.get("version") or ("1.0.0" if row["kind"] != "change" else None)
        if version is None:
            from harness import router
            from harness.orders import bump_minor
            route = router.get(row["product_id"])
            version = bump_minor(route["version"] if route else None)
        events.log("factory.fallback", order_id=row["order_id"], reason=reason[:300], release=kind,
                   version=version, level="WARNING")
        if self.deploy_fn is None:
            ledger.finish(sid, "failed")
            return self._fail(row, "fallback", f"{reason}; no deployer configured")
        repo_url, sha = await _release_commit(row, Path(pick["pack_dir"]), version, kind)
        try:
            await self.deploy_fn(order, Path(pick["pack_dir"]), version,
                                 notes=f"fallback release ({kind}): {reason}"[:500],
                                 repo_url=repo_url, commit_sha=sha)
        except Exception as e:
            ledger.finish(sid, "failed")
            return self._fail(row, "fallback", f"{reason}; deploy failed: {type(e).__name__}: {e}"[:500])
        ledger.finish(sid, "ok")
        row["state"], row["release_version"] = "live", version
        row["artifacts"]["fallback"] = {"reason": reason, "release": kind}
        self._status(row, "fallback", f"fallback release {version} ({kind}): {reason}"[:2000])
        return row


async def _release_commit(row: dict[str, Any], pack_dir: Path, version: str, kind: str) -> tuple[str, str]:
    """A fallback release still needs a real commit (mark_build_complete rejects "unknown"): copy
    the released pack into the product repo under release/<version>/, commit, push. On any git
    failure, the product repo's last commit is used (logged)."""
    a = row.get("artifacts") or {}
    repo_url, sha = a.get("repo_url", ""), a.get("commit_sha", "")
    repo_dir = Path(a["repo_dir"]) if a.get("repo_dir") else None
    if repo_dir is None or not (repo_dir / ".git").exists():
        return repo_url, sha
    try:
        import asyncio
        import os
        import shutil
        from harness.factory.gitprovider import make_provider
        dest = repo_dir / "release" / version
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(pack_dir, dest, ignore=shutil.ignore_patterns("__pycache__", ".git"))
        git = make_provider()
        new_sha, _ = await asyncio.to_thread(git.commit, repo_dir, issue=None, run_id=row["order_id"],
                                             stage="release", ledger_id="-",
                                             body=f"release {version}: {kind}", paths=["release"])
        if os.environ.get("FACTORY_PUSH", "1") != "0" and repo_url:
            await asyncio.to_thread(git.push, repo_dir, ["main"])
        sha = new_sha or sha
        events.log("factory.release_commit", order_id=row["order_id"], version=version, sha=sha)
    except Exception as e:
        events.log("factory.release_commit_failed", order_id=row["order_id"], error=str(e)[:300],
                   fallback_sha=sha, level="WARNING")
    return repo_url, sha


def unfinished() -> list[dict[str, Any]]:
    return [dict(r) for r in db.query("SELECT order_id, kind, state FROM factory_orders "
                                      "WHERE state NOT IN ('live', 'failed')")]
