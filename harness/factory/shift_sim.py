"""Simulated shift for rehearsals: a released pack runs through the REAL kernel against a fake world
(read tools answer from fixtures, writes are recorded and honour idempotency keys).

A shift is JSON: {"world": {<read tool>: [{args, result}]}, "deadline_s": 60, "steps": [...],
"checks": [{label, tool, args, count}]}. Steps:
  {"deliver": kind, "payload": {...}, "rid": id, "at": ISO}     a delivery (answer timed, budget 60%)
  {"webhook": type, "id": msg id, "data": {...}, "at": ISO}      a webhook (duplicates allowed)
  {"job": kind, "rid": id, "at": ISO}                            a schedule job
  {"down": [tools]} / {"up": true}                               read failures on / off
  {"drain": true, "at": ISO, "advance_s": 3600}                  the retry queue runs (virtual time moves on)
  {"change": true}                                               a change order: `on_change()` returns the
                                                                 new pack dir; the kernel switches to it
                                                                 (blue-green: same store, same world)
Reports answers (status, latency, version), effects, duplicate effects, check results and the
change's time to live."""
from __future__ import annotations

import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import yaml


class _VClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.w = time.time()            # virtual wall time: retry due times; a drain step moves it on

    def clock(self) -> float:
        return self.t

    def wall(self) -> float:
        return self.w

    async def sleep(self, s: float) -> None:
        self.t += max(0.0, float(s))


def _at(s: Any) -> datetime:
    if isinstance(s, str):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _subset(want: dict[str, Any], got: dict[str, Any]) -> bool:
    return all(got.get(k) == v for k, v in want.items())


def duplicate_effects(effects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Writes recorded more than once with identical args (the kernel must never act twice)."""
    c = Counter((e["tool"], json.dumps(e.get("args") or {}, sort_keys=True, default=str)) for e in effects)
    return [{"tool": t, "args": json.loads(a), "times": n} for (t, a), n in c.items() if n > 1]


async def run_shift(pack_dir: Path, tools: list[dict[str, Any]], shift: dict[str, Any], product: str,
                    store_path: Path, *, version: str = "1.0.0",
                    on_change: Callable[[], Awaitable[tuple[Path, str] | None]] | None = None,
                    log: Callable[..., None] | None = None) -> dict[str, Any]:
    from harness.factory.gate import Wiring
    from harness.kernel.fakeworld import FakeWorld, counter
    from harness.kernel.pack import load_pack
    from harness.kernel.runtime import Kernel
    from harness.kernel.state import KernelStore

    events: list[tuple[str, dict[str, Any]]] = []

    def _log(kind: str, **f: Any) -> None:
        events.append((kind, f))
        if log:
            log(kind, **f)

    def kernel_for(pdir: Path) -> tuple[Any, Any]:
        pack = load_pack(pdir)
        return pack, Kernel(pack, product, world, store, world_tools={t["name"]: t for t in tools}, log=_log,
                            clock=vc.clock, wall=vc.wall, sleep=vc.sleep)

    man = yaml.safe_load((pack_dir / "pack" / "manifest.yaml").read_text()) or {}
    wiring = Wiring(man)
    data: dict[str, Any] = dict(shift.get("world") or {})
    first = load_pack(pack_dir)
    ap = first.mold.approvals.effect if first.mold.approvals else None
    if ap and wiring.tool(ap):
        data[wiring.tool(ap)] = counter("approval")
    world = FakeWorld(tools, data, writes=wiring.writes)
    store = KernelStore(store_path)
    vc = _VClock()
    pack, k = kernel_for(pack_dir)
    budget = float(shift.get("deadline_s") or 60) * 0.6
    answers: list[dict[str, Any]] = []
    change: dict[str, Any] = {}
    for i, st in enumerate(shift.get("steps") or []):
        at = _at(st.get("at"))
        t0 = time.monotonic()
        if "down" in st:
            world.down = set(st["down"])
            continue
        if st.get("up"):
            world.down = set()
            continue
        if st.get("drain"):
            vc.w += float(st.get("advance_s", 3600))          # "later": every queued retry is due
            n = await k.drain_retries(now=at, budget_s=budget)
            answers.append({"step": i, "kind": "drain", "status": f"{n} retried",
                            "latency_s": round(time.monotonic() - t0, 3), "version": version})
            continue
        if st.get("change"):
            if on_change is None:
                change = {"skipped": "no change runner"}
                continue
            c0 = time.monotonic()
            got = await on_change()
            change = {"live_s": round(time.monotonic() - c0, 1), "from": version}
            if got:
                new_dir, new_version = got
                pack, k = kernel_for(Path(new_dir))      # switch: later items go to the new version
                version = new_version
                change.update({"to": version, "pack_dir": str(new_dir)})
            else:
                change["to"] = None
            continue
        try:
            if st.get("deliver") or st.get("job"):
                kind = st.get("deliver") or st.get("job")
                res = await k.deliver(kind, st.get("payload") or {}, st.get("rid") or f"step-{i}", now=at,
                                      budget_s=budget)
            elif st.get("webhook"):
                kind = st["webhook"]
                res = await k.webhook(st.get("id") or f"wh-{i}", {"type": kind, "timestamp": at.isoformat(),
                                                                 "data": st.get("data") or {}})
            else:
                continue
        except Exception as e:     # the kernel must never raise
            res = {"status": "error", "summary": f"{type(e).__name__}: {e}"[:200]}
        lat = round(time.monotonic() - t0, 3)
        answers.append({"step": i, "kind": kind, "rid": st.get("rid") or st.get("id"),
                        "status": res.get("status"), "summary": str(res.get("summary") or "")[:160],
                        "latency_s": lat, "over_budget": lat > budget, "version": version})
    checks = []
    for c in shift.get("checks") or []:
        n = sum(1 for e in world.effects if e["tool"] == c["tool"] and _subset(c.get("args") or {}, e["args"]))
        checks.append({"label": c["label"], "want": c["count"], "got": n, "ok": n == c["count"]})
    errors = [f for kind, f in events if kind in ("kernel.error", "kernel.job_error")]
    return {"answers": answers, "effects": world.effects, "duplicates": duplicate_effects(world.effects),
            "checks": checks, "change": change, "budget_s": budget, "errors": errors[:10],
            "statuses": dict(Counter(str(a["status"]) for a in answers))}
