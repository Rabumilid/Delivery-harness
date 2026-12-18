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
from harness.factory.agents import examiner_rows as R
from harness.factory.agents.common import Services
from harness.factory.agents.planner import calc_rules, load_mold
from harness.factory.agents.shapes import conform_fixtures, normalise_expect, result_skeleton, result_skeletons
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
    not_rule: str | None = None                  # derived boundary: this rule must NOT decide
    once: list[str] = Field(default_factory=list)  # duplicate / re-send: each at most once
    no_text: list[str] = Field(default_factory=list)  # markers that must never reach tool args


class Scenario(BaseModel):
    id: str
    rules: list[str] = Field(default_factory=list)
    safety: bool = False
    fixtures: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    steps: list[Step]
    expect: Expect = Field(default_factory=Expect)
    down: list[str] = Field(default_factory=list)  # read tools answering 503 throughout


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


ROW_SYSTEM = (
    "You are an independent tester. You never see the implementation. From ONE rule of the client's "
    "mold (plus the context it needs) write test-case rows a correct implementation must pass.\n" + R.ROW_SPEC)


def _rule_line(r: Any) -> str:
    return f"{r.id} p={r.priority} when={C.clip(json.dumps(r.when), 160)} then={C.clip(json.dumps(r.then), 100)}"


def rule_user(m: Mold, r: Any, man: dict[str, Any], skel: dict[str, Any]) -> str:
    """Only what one rule needs: the rule, its kind, the read paths, the rules tried before it, the
    facts / params / derived values / calcs / effects it (or those earlier rules) use."""
    kinds = R.rule_kinds(m, r)
    kind = kinds[0] if kinds else ""
    kdef = next((k for k in m.delivery_kinds if k.kind == kind), None)
    earlier = [x for x in m.rules_for(kind) if x.id != r.id]
    order = [x.id for x in m.rules_for(kind)]
    earlier = [x for x in earlier if r.id in order and order.index(x.id) < order.index(r.id)]
    scope = [r.when, r.then] + [x.when for x in earlier]
    facts = R._names(scope, "fact")
    params = R._names(scope, "param")
    vars_ = R._names(scope, "var")
    for v in list(vars_):
        d = m.derive.get(v)
        facts |= R._names(d, "fact")
        params |= R._names(d, "param")
    calcs = R._names(r.then, "calc")
    effects = set(R._names(r.then, "effect")) | set(R._names(r.then, "money")) | set(R.money_effects(m))
    parts = ["TARGET RULE:", json.dumps(r.model_dump(by_alias=True, exclude_defaults=True), default=str)]
    if kdef is not None:
        parts += [f"KIND {kdef.kind}: entity_key={kdef.entity_key} time={kdef.time or '-'} "
                  f"text={','.join(kdef.text) or '-'}",
                  "READ RESULT PATHS (alias.path = sample value):",
                  R.read_paths(skel, R.alias_tools(kdef, man))]
    elif kind in R.job_kinds(m):
        job = next((j for j in m.schedule_jobs if (j.get("kind") or f"schedule.{j.get('name')}") == kind), {})
        parts += [f"SCHEDULE JOB {kind}: {json.dumps(job, default=str)[:600]} (rows: set nothing, give 'at')"]
    elif kind in R.webhook_types(m):
        parts += [f"WEBHOOK {kind}: rows give 'data' (the event data object)"]
    if earlier:
        parts += ["RULES TRIED BEFORE IT (a row must not match these first):"] + [_rule_line(x) for x in earlier[:12]]
    fdefs = [f for f in m.facts if f.name in facts]
    if fdefs:
        parts.append("FACTS (from customer text by keywords; unmatched -> false / first value):")
        parts += [f"{f.name}: {f.type} {f.values or ''} keywords={json.dumps(f.keywords)[:240]}"
                  + (" SAFETY" if f.safety else "") for f in fdefs]
    pv = m.param_defaults()
    if pv:
        parts.append("PARAMS: " + ", ".join(f"{k}={json.dumps(v)}" for k, v in pv.items()
                                            if k in params or len(pv) <= 12))
    dv = {v: m.derive[v] for v in vars_ if v in m.derive}
    if dv:
        parts.append("DERIVED: " + json.dumps(dv)[:800])
    for c in m.calcs:
        if c.name in calcs:
            parts.append(f"CALC {c.name}: {C.clip(c.spec, 700)} examples={json.dumps(c.examples)[:400]}")
    binds = man.get("bindings") or {}
    eff = [f"{e}: {b['tool']}({', '.join(f'{a}={s}' for a, s in (b.get('args') or {}).items())})"
           for e, b in binds.items() if e in effects]
    if eff:
        parts += ["EFFECTS (expected fx args use these tool argument names):"] + eff
    parts.append(f"HANDOFF STATUS: {m.handoff.status}")
    if m.approvals and m.approvals.param:
        parts.append(f"APPROVAL: {m.approvals.effect} when the amount is {m.approvals.comparison} "
                     f"param {m.approvals.param}; the plan waits (deferred) until 'approve' decides")
    parts.append(f"WRITE 1-{R.MAX_ROWS_PER_RULE} ROWS FOR RULE {r.id}.")
    return "\n".join(parts)


def parse_rows(raw: Any, rid: str, m: Mold, man: dict[str, Any], skel: dict[str, Any]
               ) -> tuple[list[R.Row], list[dict[str, Any]]]:
    items = raw.get("rows") if isinstance(raw, dict) else raw
    good: list[R.Row] = []
    dropped: list[dict[str, Any]] = []
    for i, it in enumerate(items if isinstance(items, list) else []):
        try:
            row = R.Row.model_validate(it)
        except ValidationError as e:
            dropped.append({"rule": rid, "i": i, "problems": [str(e)[:200]]})
            continue
        row.id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(row.id or i))[:20] or str(i)
        actions = {"handoff", "hand_off", "ask", "escalate"}       # rule actions written as effects
        if any(f.e in actions and f.e not in m.effects for f in row.fx):
            if row.status is None and any(f.e in ("handoff", "hand_off", "escalate") for f in row.fx):
                row.status = m.handoff.status
            row.fx = [f for f in row.fx if not (f.e in actions and f.e not in m.effects)]
        row.no = [n for n in row.no if not (n in actions and n not in m.effects)]
        for k in ("dup", "resend", "down", "not_rule", "no_text", "safety", "any_rule"):
            setattr(row, k, R.Row.model_fields[k].get_default(call_default_factory=True))
        sc, problems = R.compile_row(row, rid, m, man, skel, sid=f"x-{rid}-{row.id}")
        if sc is None:
            dropped.append({"rule": rid, "i": i, "problems": problems[:4]})
            continue
        try:
            Scenario.model_validate(sc)
        except ValidationError as e:
            dropped.append({"rule": rid, "i": i, "problems": [str(e)[:200]]})
            continue
        if row.id not in {g.id for g in good}:
            good.append(row)
    return good[:R.MAX_ROWS_PER_RULE], dropped


def _safe_id(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s)[:80]


def _order(m: Mold, ids: set[str]) -> list[str]:
    """Rules that move money or write effects first, then replies, then the rest (catch-alls last)."""
    def rank(r: Any) -> int:
        t = json.dumps(r.then)
        return 0 if ('"money"' in t or '"effect"' in t) else 1 if '"reply"' in t else 2 if r.when else 3
    return [r.id for r in sorted((r for r in m.rules if r.id in ids), key=rank)]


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
    kept: list[dict[str, Any]] = []
    for f in sorted(hdir.glob("*.json")):
        rec = json.loads(f.read_text())
        rules = set(rec.get("rules") or [])
        if rules <= rule_ids and not (rules & changed):
            kept.append(rec)
        else:
            f.unlink()                       # removed or changed rules: rewritten below
    read_tools = {b["tool"] for b in (man.get("reads") or {}).values()}
    skel = {t: result_skeleton(prof, t) for t in read_tools}
    rules = {r.id: r for r in m.rules}
    model_rows: dict[str, list[R.Row]] = {}
    by: dict[str, dict[str, Any]] = {}
    dropped: list[dict[str, Any]] = []
    model = provider = maker = None
    calls = 0
    for rid in _order(m, changed):          # one rule per call: short prompt, short output
        if ctx.left() < 30:
            events.log("examiner.out_of_time", order_id=ctx.order_id, rule=rid)
            break

        def validate(d: Any, rid: str = rid) -> None:
            g, dr = parse_rows(d, rid, m, man, skel)
            if not g:
                raise ValueError("no usable row: " + "; ".join(p for x in dr[:2] for p in x["problems"][:2])[:300])
        try:
            res = await C.model_json(svc, ctx, "examiner", ROW_SYSTEM, rule_user(m, rules[rid], man, skel),
                                     validate=validate)
        except StageFallback as e:
            events.log("examiner.rule_fallback", order_id=ctx.order_id, rule=rid, reason=e.reason)
            continue
        calls += 1
        got, dr = parse_rows(res.data, rid, m, man, skel)
        dropped += dr
        model, provider = res.model_id, res.provider
        spec = svc.router(ctx.order.get("run_id") or "", ctx.product_id).registry.models.get(model)
        maker = getattr(spec, "maker", None)
        model_rows[rid] = got
        for row in got:
            by[f"{rid}:{row.id}"] = {"source": "model", "model": model, "provider": provider, "maker": maker}
    derived = R.derived_rows(model_rows, m, man)
    new: list[dict[str, Any]] = []
    for rid, rows in model_rows.items():
        for row in rows:
            new.append({"id": f"s-{rid}-{row.id}", "rules": [rid], "row": row.model_dump(exclude_defaults=True),
                        "_by": by[f"{rid}:{row.id}"]})
    n_derived = 0
    for rid, row in derived:
        sc, _ = R.compile_row(row, rid, m, man, skel, sid=f"d-{rid}-{row.id}")
        if sc is None:
            continue
        n_derived += 1
        new.append({"id": f"d-{rid}-{row.id}", "rules": [rid], "row": row.model_dump(exclude_defaults=True),
                    "_by": {"source": "derived", "from": by.get(f"{rid}:{row.id.split('-')[0]}", {}).get("model")}})
    covered = {r for rec in kept + new for r in rec.get("rules") or []}
    missing = {r for r in changed if r not in covered}
    templates = 0
    if missing:                                          # last fallback only, and logged as such
        tpl, _ = parse_scenarios({"scenarios": template_scenarios(m, prof, man, missing)}, m, read_tools)
        for s in tpl:
            rec = s.model_dump(exclude_defaults=True)
            rec["_by"] = {"source": TEMPLATE_SOURCE, "model": None, "provider": None, "maker": None}
            new.append(rec)
        templates = len(tpl)
        events.log("examiner.template_checks", order_id=ctx.order_id, rules=sorted(missing), written=templates)
    taken = {rec["id"] for rec in kept}
    for rec in new:
        sid = rec["id"] if rec["id"] not in taken else f"{rec['id']}-{m.version}"
        rec["id"] = sid
        taken.add(sid)
        rec["_by"] = {**rec.get("_by", {}), "mold_version": m.version}
        C.write_json(hdir / f"{_safe_id(sid)}.json", rec)
    allrec = kept + new
    coverage = {r: sorted(x["id"] for x in allrec if r in (x.get("rules") or [])) for r in sorted(rule_ids)}
    uncovered = [r for r, ids in coverage.items() if not ids]
    by_model = sum(len(v) for v in model_rows.values())
    C.write_json(checks.path / "coverage.json", {"mold_version": m.version, "rules": coverage,
                                                 "uncovered": uncovered})
    meta = {"mold_version": m.version, "mold": m.model_dump(by_alias=True, exclude_defaults=True),
            "last_model": model, "last_provider": provider, "last_maker": maker, "at": time.time(),
            "dropped": dropped[:30], "kept": len(kept), "new": len(new), "batches": calls,
            "by_model": by_model, "by_derived": n_derived, "by_template": templates,
            "rules_with_model_rows": len(model_rows), "rules_changed": len(changed)}
    C.write_json(meta_p, meta)
    sha = await C.commit(svc, checks, ctx, "examining",
                         body=f"{len(new)} new, {len(kept)} kept, {len(uncovered)} rule(s) uncovered")
    note = (f"holdouts: {by_model} rows by model ({model or 'none'}, {calls} calls, "
            f"{len(model_rows)}/{len(changed)} rules), {n_derived} derived, {templates} by template, "
            f"{len(kept)} kept, {len(dropped)} dropped, {len(uncovered)} rule(s) uncovered")
    return StageResult("ok", {"checks_dir": str(checks.path), "holdouts": len(allrec),
                              "by_model": by_model, "by_derived": n_derived, "by_template": templates,
                              "uncovered": uncovered[:30]}, note=note, commit_sha=sha)
