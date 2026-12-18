"""Examiner: holdout scenarios from the mold ONLY (never the code), by a model whose MAKER differs
from the builder's (the router enforces it). Stored in the separate checks repo/store, which the
builder workspace never sees; the gate tells the builder only rule ids + pass/fail.

Change order: scenarios for unchanged rules are kept; the examiner writes new ones only for rules
that changed (or whose params changed). The gate always runs the full suite."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from harness import events
from harness.factory.agents import common as C
from harness.factory.agents.common import Services
from harness.factory.agents.planner import calc_rules, load_mold
from harness.factory.agents.shapes import conform_fixtures, normalise_expect, result_skeletons
from harness.factory.agents.template_checks import SOURCE as TEMPLATE_SOURCE, template_scenarios
from harness.factory.agents.spec import MOLD_SPEC, SCENARIO_SPEC
from harness.factory.orchestrator import StageCtx, StageResult
from harness.kernel.mold import Mold

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
MAX_SCENARIOS = 40
BATCH_RULES = 4

EXAMINER_SYSTEM = (
    "You are an independent tester. You never see the implementation. From the mold (the client's "
    "rules) write holdout scenarios a correct implementation must pass. Expected amounts are integer "
    "cents you compute yourself from the rules and fixtures.\n" + SCENARIO_SPEC +
    '\nOUTPUT: {"scenarios": [...]} with at most ' + str(MAX_SCENARIOS) + " scenarios.\n"
    "Mold format reference:\n" + MOLD_SPEC)


class Step(BaseModel):
    deliver: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    at: str | None = None
    rid: str | None = None
    webhook: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    id: str | None = None
    job: str | None = None


class Expect(BaseModel):
    rule: str | None = None
    status: str | None = None
    effects: list[dict[str, Any]] = Field(default_factory=list)
    no_effects: list[str] = Field(default_factory=list)
    cites: list[str] = Field(default_factory=list)


class Scenario(BaseModel):
    id: str
    rules: list[str] = Field(default_factory=list)
    safety: bool = False
    fixtures: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    steps: list[Step]
    expect: Expect = Field(default_factory=Expect)


def scenario_problems(s: Scenario, m: Mold, read_tools: set[str]) -> list[str]:
    p: list[str] = []
    if not ID_RE.match(s.id):
        p.append("bad id")
    kinds = {k.kind for k in m.delivery_kinds}
    jobs = {str(j.get("kind")) for j in m.schedule_jobs}
    hooks = {str(w.get("type")) for w in m.webhooks}
    rule_ids = {r.id for r in m.rules}
    if not s.steps:
        p.append("no steps")
    for st in s.steps:
        set_ = [k for k in ("deliver", "webhook", "job") if getattr(st, k)]
        if len(set_) != 1:
            p.append("each step needs exactly one of deliver/webhook/job")
        elif st.deliver and st.deliver not in kinds:
            p.append(f"unknown kind {st.deliver}")
        elif st.job and st.job not in jobs:
            p.append(f"unknown job {st.job}")
        elif st.webhook and st.webhook not in hooks:
            p.append(f"unknown webhook {st.webhook}")
    for t, rows in s.fixtures.items():
        if t not in read_tools:
            p.append(f"fixture for {t}, which is not a read tool the pack uses")
        if not isinstance(rows, list) or not all(isinstance(r, dict) and "result" in r for r in rows):
            p.append(f"fixture {t} must be a list of {{args, result}}")
    if s.rules and not set(s.rules) <= rule_ids:
        p.append(f"unknown rules {sorted(set(s.rules) - rule_ids)}")
    if s.expect.rule and s.expect.rule not in rule_ids:
        p.append(f"expect.rule {s.expect.rule} unknown")
    effs = set(m.effects)
    for e in s.expect.effects:
        if e.get("effect") not in effs:
            p.append(f"expect effect {e.get('effect')} unknown")
        amt = e.get("amount")
        if amt is not None and (not isinstance(amt, int) or isinstance(amt, bool)):
            p.append("amount must be integer cents or null")
    if not set(s.expect.no_effects) <= effs:
        p.append("no_effects names unknown effects")
    return p


def parse_scenarios(raw: Any, m: Mold, read_tools: set[str], prof: Any = None
                    ) -> tuple[list[Scenario], list[dict[str, Any]]]:
    good, dropped = [], []
    items = (raw or {}).get("scenarios") if isinstance(raw, dict) else None
    handoff_rules = {r.id for r in m.rules if any(isinstance(a, dict) and "handoff" in a for a in r.then)}
    for i, item in enumerate(items or []):
        normalise_expect(item, set(m.effects), m.handoff.status)
        ex = item.get("expect") if isinstance(item, dict) else None
        if isinstance(ex, dict) and ex.get("rule") in handoff_rules and ex.get("status"):
            ex["status"] = m.handoff.status            # a hand-off rule always ends in the hand-off status
        if prof is not None and isinstance(item, dict) and isinstance(item.get("fixtures"), dict):
            if conform_fixtures(item["fixtures"], prof):
                events.log("examiner.fixture_renested", scenario=str(item.get("id"))[:80])
        try:
            s = Scenario.model_validate(item)
        except ValidationError as e:
            dropped.append({"index": i, "why": e.errors()[0]["msg"]})
            continue
        probs = scenario_problems(s, m, read_tools)
        if probs:
            dropped.append({"id": s.id, "why": "; ".join(probs[:4])})
        else:
            good.append(s)
    return good[:MAX_SCENARIOS], dropped


def changed_rules(old: Mold | None, new: Mold) -> set[str]:
    if old is None:
        return {r.id for r in new.rules}
    before = {r.id: C.h(r.model_dump(by_alias=True)) for r in old.rules}
    changed = {r.id for r in new.rules if before.get(r.id) != C.h(r.model_dump(by_alias=True))}
    oldp = {p.name: C.h(p.model_dump()) for p in old.params}
    moved = {p.name for p in new.params if oldp.get(p.name) != C.h(p.model_dump())}
    for r in new.rules:
        text = json.dumps(r.model_dump(by_alias=True))
        if any(f'"{n}"' in text for n in moved):
            changed.add(r.id)
    oldc = {c.name: C.h(c.model_dump()) for c in old.calcs}
    users = calc_rules(new)                 # rules using a calc (directly or through derive)
    for c in new.calcs:
        inputs = json.dumps(c.model_dump())
        if oldc.get(c.name) != C.h(c.model_dump()) or any(n in inputs for n in moved):
            changed |= set(users.get(c.name, []))
    for v, expr in new.derive.items():      # rules using a derived value that reads a moved param
        if any(f'"{n}"' in json.dumps(expr) for n in moved):
            changed |= {r.id for r in new.rules if f'"var": "{v}"' in json.dumps(r.model_dump(by_alias=True))}
    if moved and new.approvals and new.approvals.param in moved:
        changed |= {r.id for r in new.rules if '"approval": true' in json.dumps(r.model_dump(by_alias=True))}
    return changed


def _user(m: Mold, prof, man: dict[str, Any], only: set[str] | None) -> str:
    keep = ("delivery_kinds", "facts", "params", "derive", "calcs", "effects", "approvals", "handoff",
            "schedule_jobs", "webhooks", "change_policy", "rules")
    d = m.model_dump(by_alias=True, exclude_defaults=True)
    slim = {k: d[k] for k in keep if k in d}
    slim["handoff"] = m.handoff.model_dump()          # defaults matter: the status value is checked
    others = ""
    if only is not None:
        slim["rules"] = [r for r in d.get("rules") or [] if r.get("id") in only]
        others = "\n".join(f"{r.id} p={r.priority} kind={r.kind} when={C.clip(json.dumps(r.when), 140)}"
                           for r in m.rules if r.id not in only)
    reads = "\n".join(f"{role} -> {b['tool']}" for role, b in (man.get("reads") or {}).items())
    binds = "\n".join(f"{e}: {b['tool']}({', '.join(f'{a}={s}' for a, s in b['args'].items())})"
                      for e, b in (man.get("bindings") or {}).items())
    read_tools = {b["tool"] for b in (man.get("reads") or {}).values()}
    tools = "\n".join(line for line in C.tools_compact(prof, "read").splitlines()
                      if line.split("(")[0] in read_tools)
    parts = ["MOLD:", yaml.safe_dump(slim, sort_keys=False, allow_unicode=True)[:16000],
             "READ ROLES -> TOOLS:", reads, "READ TOOLS:", tools,
             "EFFECT BINDINGS (expected effect args use these tool argument names):", binds,
             "READ TOOL RESULTS (a fixture result has exactly this nesting; change values only):",
             result_skeletons(prof, read_tools)]
    if only is not None:
        if others:
            parts += ["OTHER RULES (tried in priority order too; make sure they do not match first):", others]
        parts.append("WRITE 1-2 SCENARIOS PER RULE, ONLY FOR: " + ", ".join(sorted(only)) + " (max 8)")
    return "\n".join(parts)


async def run_examining(svc: Services, ctx: StageCtx) -> StageResult:
    from harness.factory.models.router import StageFallback
    prof = C.load_profile(ctx)
    prod = await C.product_repo(svc, ctx)
    m = load_mold(prod.path)
    man = yaml.safe_load((prod.path / "pack" / "manifest.yaml").read_text()) or {}
    checks = await C.checks_repo(svc, ctx)
    hdir = checks.path / "holdouts"
    hdir.mkdir(parents=True, exist_ok=True)
    meta_p = checks.path / "meta.json"
    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    old_mold = Mold.model_validate(meta["mold"]) if meta.get("mold") else None
    changed = changed_rules(old_mold, m)
    rule_ids = {r.id for r in m.rules}
    kept: list[Scenario] = []
    for f in sorted(hdir.glob("*.json")):
        s = Scenario.model_validate(json.loads(f.read_text()))
        if set(s.rules) <= rule_ids and not (set(s.rules) & changed):
            kept.append(s)
        else:
            f.unlink()                       # removed or changed rules: rewritten below
    read_tools = {b["tool"] for b in (man.get("reads") or {}).values()}
    only = changed if old_mold is not None else None
    new: list[Scenario] = []
    dropped: list[dict[str, Any]] = []
    model = provider = maker = None
    by: dict[str, dict[str, Any]] = {}
    batches = templates = 0
    if changed:
        todo = [r.id for r in m.rules if r.id in changed]
        for i in range(0, len(todo), BATCH_RULES):          # small batches: short outputs, free-tier TPM
            batch = set(todo[i:i + BATCH_RULES])
            if ctx.left() < 30:
                events.log("examiner.out_of_time", order_id=ctx.order_id, rules=sorted(batch))
                break

            def validate(d: Any, batch: set[str] = batch) -> None:
                g, _ = parse_scenarios(d, m, read_tools, prof)
                if not g:
                    raise ValueError("no valid scenario in the output")
            try:
                res = await C.model_json(svc, ctx, "examiner", EXAMINER_SYSTEM, _user(m, prof, man, batch),
                                         validate=validate)
            except StageFallback as e:
                events.log("examiner.batch_fallback", order_id=ctx.order_id, rules=sorted(batch), reason=e.reason)
                continue
            batches += 1
            got, dr = parse_scenarios(res.data, m, read_tools, prof)
            model, provider = res.model_id, res.provider
            spec = svc.router(ctx.order.get("run_id") or "", ctx.product_id).registry.models.get(model)
            maker = getattr(spec, "maker", None)
            got = [s for s in got if s.id not in by]          # a batch may repeat an earlier id
            for s in got:
                by[s.id] = {"source": "model", "model": model, "provider": provider, "maker": maker}
            new += got
            dropped += dr
        covered = {r for s in kept + new for r in s.rules}
        missing = {r for r in changed if r not in covered}
        if missing:                                          # last fallback only, and logged as such
            tpl, _ = parse_scenarios({"scenarios": template_scenarios(m, prof, man, missing)}, m, read_tools)
            for s in tpl:
                by[s.id] = {"source": TEMPLATE_SOURCE, "model": None, "provider": None, "maker": None}
            new += tpl
            templates = len(tpl)
            events.log("examiner.template_checks", order_id=ctx.order_id, rules=sorted(missing), written=templates)
    taken = {s.id for s in kept}
    for s in new:
        src = by.get(s.id, {"source": "model", "model": model, "provider": provider, "maker": maker})
        sid = s.id if s.id not in taken else f"{s.id}-{m.version}"
        s.id = sid
        taken.add(sid)
        rec = s.model_dump(exclude_defaults=True)
        rec["_by"] = {**src, "mold_version": m.version}
        C.write_json(hdir / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', sid)}.json", rec)
    allsc = kept + new
    coverage = {r: sorted(s.id for s in allsc if r in s.rules) for r in sorted(rule_ids)}
    uncovered = [r for r, ids in coverage.items() if not ids]
    C.write_json(checks.path / "coverage.json", {"mold_version": m.version, "rules": coverage,
                                                 "uncovered": uncovered})
    meta = {"mold_version": m.version, "mold": m.model_dump(by_alias=True, exclude_defaults=True),
            "last_model": model, "last_provider": provider, "last_maker": maker, "at": time.time(),
            "dropped": dropped[:30], "kept": len(kept), "new": len(new), "batches": batches,
            "by_model": len(new) - templates, "by_template": templates}
    C.write_json(meta_p, meta)
    sha = await C.commit(svc, checks, ctx, "examining",
                         body=f"{len(new)} new, {len(kept)} kept, {len(uncovered)} rule(s) uncovered")
    note = (f"holdouts: {len(new) - templates} by model ({model or 'none'}), {templates} by template, {len(kept)} kept, "
            f"{len(dropped)} dropped, {len(uncovered)} rule(s) uncovered")
    return StageResult("ok", {"checks_dir": str(checks.path), "holdouts": len(allsc),
                              "by_model": len(new) - templates, "by_template": templates,
                              "uncovered": uncovered[:30]}, note=note, commit_sha=sha)
