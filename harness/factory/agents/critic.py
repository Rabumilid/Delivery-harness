"""Mold critic (deterministic, no model): schema, references, coverage of the world's kinds,
status values the world accepts, manifest checks. The issue list goes back to the mold writer
for one repair pass. Issues starting with "warn:" do not block a release."""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from harness.factory.agents.common import world_tools
from harness.factory.profile.models import WorldProfile
from harness.kernel.manifest import Manifest, check_manifest
from harness.kernel.mold import Mold, validate_mold

SAFE_FALLBACK_KINDS = ("delivery", "schedule")


def _status_values(mold: Mold, man: dict[str, Any], prof: WorldProfile) -> list[str]:
    b = (man.get("bindings") or {}).get(mold.handoff.status_effect) or {}
    tool = next((t for t in prof.tools if t.name == b.get("tool")), None)
    if not tool:
        return []
    arg = next((a for a, src in (b.get("args") or {}).items() if src == "$status"), None)
    return list(tool.enum_args.get(arg, [])) if arg else []


def _statuses_used(mold: Mold) -> set[str]:
    out = {mold.handoff.status} if mold.handoff.status else set()

    def walk(acts: list[dict[str, Any]]) -> None:
        for a in acts or []:
            if isinstance(a, dict) and isinstance(a.get("status"), str):
                out.add(a["status"])
    for r in mold.rules:
        walk(r.then)
        walk(r.on_unavailable)
    if mold.approvals:
        walk(mold.approvals.on_reject)
    return out


def critique(mold_dict: Any, prof: WorldProfile, man: dict[str, Any],
             man_issues: list[str]) -> tuple[Mold | None, list[str]]:
    try:
        mold = Mold.model_validate(mold_dict)
    except ValidationError as e:
        return None, [f"schema: {'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:20]]
    roles = {r for t in prof.tools if t.access in ("read", "write") for r in t.roles}
    issues = validate_mold(mold, profile_roles=roles)
    issues += man_issues
    try:
        issues += check_manifest(Manifest.model_validate(man), mold, world_tools(prof))
    except ValidationError as e:
        issues.append(f"manifest: {e.errors()[0]['msg']}")
    handled = {k.kind for k in mold.delivery_kinds} | {str(j.get("kind")) for j in mold.schedule_jobs}
    for k in prof.view.kinds:
        if k.channel in SAFE_FALLBACK_KINDS and k.name not in handled:
            issues.append(f"kind {k.name} ({k.channel}) arrives from the world but the mold does not handle it")
        if k.channel == "webhook" and k.name not in {w.get("type") for w in mold.webhooks}:
            issues.append(f"webhook {k.name} arrives from the world but is not in webhooks")
    for j in mold.schedule_jobs:
        for key in ("name", "kind", "handler"):
            if not j.get(key):
                issues.append(f"schedule job {j.get('name') or '?'}: missing {key}")
    if mold.approvals and mold.approvals.decision_event and \
            mold.approvals.decision_event not in {w.get("type") for w in mold.webhooks}:
        issues.append(f"approvals.decision_event {mold.approvals.decision_event} is not in webhooks")
    allowed = _status_values(mold, man, prof)
    if allowed:
        for s in sorted(_statuses_used(mold) - set(allowed)):
            issues.append(f"status {s!r} is not accepted by the world (allowed: {', '.join(allowed)})")
    for r in mold.rules:
        if not r.cite:
            issues.append(f"warn: rule {r.id} cites nothing")
    issues += _fact_issues(mold)
    issues += _money_issues(mold)
    return mold, issues


def _money_issues(mold: Mold) -> list[str]:
    out: list[str] = []
    ap = mold.approvals
    if ap and ap.effect in mold.effects and not mold.effects[ap.effect].role.startswith("approval."):
        out.append(f"approvals.effect {ap.effect!r} has role {mold.effects[ap.effect].role!r}: it must be the "
                   f"effect that ASKS for approval (role approval.request), not the one that moves money")
    for r in mold.rules:
        for a in r.then:
            if isinstance(a, dict) and isinstance(a.get("effect"), str) and a["effect"] in mold.effects \
                    and mold.effects[a["effect"]].money:
                out.append(f"rule {r.id}: money effect {a['effect']!r} used as a plain effect; write "
                           f"{{money: {a['effect']}, calc: <calc>, approval: true}} (the kernel applies the limit)")
    return out


def _refs(v: Any, key: str) -> set[str]:
    out: set[str] = set()
    if isinstance(v, dict):
        for k, x in v.items():
            if k == key and isinstance(x, str):
                out.add(x)
            else:
                out |= _refs(x, key)
    elif isinstance(v, list):
        for x in v:
            out |= _refs(x, key)
    return out


def _fact_issues(mold: Mold) -> list[str]:
    """Facts come only from customer text; rules that change things must tell requests apart."""
    out: list[str] = []
    for f in mold.facts:
        kw = f.keywords
        words = [w for ws in (kw.values() if isinstance(kw, dict) else [kw]) for w in (ws or [])]
        if f.type in ("enum", "bool") and not words:
            out.append(f"fact {f.name!r} has no keywords: a fact is read only from the customer's text by "
                       f"keywords; a value from a record (type, status, plan, decision) is {{path: alias.field}}")
    for k in mold.delivery_kinds:
        if not k.text:
            continue
        acting = [r for r in mold.rules if (r.kind == k.kind or (isinstance(r.kind, list) and k.kind in r.kind))
                  and any(isinstance(a, dict) and ("effect" in a or "money" in a) for a in r.then)]
        blind = [r.id for r in acting if not (_refs(r.when, "fact") | _vars_facts(mold, r.when))]
        if len(blind) >= 2:
            out.append(f"kind {k.kind}: rules {', '.join(blind)} change things but read no fact from the "
                       f"customer's text, so they cannot tell requests apart; add an enum fact (e.g. intent) "
                       f"with keywords for each request type and put it in each of these rules' when")
    return out


def _vars_facts(mold: Mold, cond: Any) -> set[str]:
    return {f for v in _refs(cond, "var") for f in _refs(mold.derive.get(v), "fact")}


def blocking(issues: list[str]) -> list[str]:
    return [i for i in issues if not i.startswith("warn:")]
