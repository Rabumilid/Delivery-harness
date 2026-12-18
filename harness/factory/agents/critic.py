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
    return mold, issues


def blocking(issues: list[str]) -> list[str]:
    return [i for i in issues if not i.startswith("warn:")]
