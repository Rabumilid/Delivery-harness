"""Mold schema (FACTORY_DESIGN section 6) and its deterministic validator.

The validator is the mold critic's deterministic half: schema, references (facts, params, vars,
calcs, templates, effects, roles), sources, a rule path for every delivery kind, unreachable
rules. It returns a list of issues; "warn:" issues do not block.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

OPERAND_KEYS = ("fact", "path", "param", "var", "calc", "days_between", "hours_between", "weekday",
                "local_time", "local_date", "cutoff", "now", "len", "lit")
OPS = ("eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "missing", "present")


class _M(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class Sourced(_M):
    source: str = ""
    default: bool = False
    reason: str = ""


class FactDef(Sourced):
    name: str
    type: str                                   # enum | bool | id | ids | map
    values: list[str] = Field(default_factory=list)
    keywords: dict[str, list[str]] | list[str] = Field(default_factory=dict)
    safety: bool = False


class ParamVersion(_M):
    value: Any
    effective_from: str = "start"
    source: str = ""


class ParamDef(Sourced):
    name: str
    value: Any = None
    comparison: str | None = None
    versions: list[ParamVersion] = Field(default_factory=list)


class RuleDef(Sourced):
    id: str
    priority: int = 100
    kind: str | list[str] = "*"
    when: Any = None                            # None = always
    then: list[dict[str, Any]] = Field(default_factory=list)
    on_unavailable: list[dict[str, Any]] = Field(default_factory=list)
    cite: list[str] = Field(default_factory=list)
    summary: str = ""
    continue_: bool = Field(default=False, alias="continue")


class CalcDef(_M):
    name: str
    inputs: list[str] = Field(default_factory=list)
    returns: str = "cents"
    spec: str = ""
    examples: list[dict[str, Any]] = Field(default_factory=list)


class EffectDef(_M):
    role: str
    money: bool = False


class KindDef(_M):
    kind: str
    entity: str = ""
    entity_key: str = ""
    gather: list[dict[str, Any]] = Field(default_factory=list)
    text: list[str] = Field(default_factory=list)   # snapshot paths of customer text: extraction only
    time: str = ""                                  # snapshot path of the entity's own time


class Approvals(_M):
    effect: str = "request_approval"
    param: str = ""
    comparison: str = "strictly_above"          # strictly_above | at_or_above
    max_lines_above: int = 1
    subject_template: str = ""
    hold_template: str = ""
    cite: list[str] = Field(default_factory=list)
    on_reject: list[dict[str, Any]] = Field(default_factory=list)
    decision_event: str = ""


class Handoff(_M):
    note_effect: str = "note"
    status_effect: str = "set_status"
    status: str = "with_person"
    note_template: str = ""


class Replies(_M):
    effect: str = "reply"
    sign_off: str = ""
    style: str = ""
    sort_cites: bool = False


class Mold(_M):
    version: str = "1"
    client: dict[str, Any] = Field(default_factory=dict)
    timezone: str = ""                      # IANA zone of the client (weekday / local time / dates); "" = each time's own offset
    personas: list[dict[str, Any]] = Field(default_factory=list)
    delivery_kinds: list[KindDef] = Field(default_factory=list)
    facts: list[FactDef] = Field(default_factory=list)
    params: list[ParamDef] = Field(default_factory=list)
    derive: dict[str, Any] = Field(default_factory=dict)
    rules: list[RuleDef] = Field(default_factory=list)
    calcs: list[CalcDef] = Field(default_factory=list)
    effects: dict[str, EffectDef] = Field(default_factory=dict)
    approvals: Approvals | None = None
    handoff: Handoff = Field(default_factory=Handoff)
    replies: Replies = Field(default_factory=Replies)
    schedule_jobs: list[dict[str, Any]] = Field(default_factory=list)
    webhooks: list[dict[str, Any]] = Field(default_factory=list)
    change_policy: dict[str, Any] = Field(default_factory=dict)
    errors: dict[str, Any] = Field(default_factory=dict)   # read_retry_seconds, max_retries
    open_questions: list[Any] = Field(default_factory=list)
    changelog: list[dict[str, Any]] = Field(default_factory=list)

    def param_defaults(self) -> dict[str, Any]:
        return {p.name: p.value for p in self.params}

    def rules_for(self, kind: str) -> list[RuleDef]:
        def matches(r: RuleDef) -> bool:
            ks = [r.kind] if isinstance(r.kind, str) else r.kind
            return "*" in ks or kind in ks
        idx = {id(r): i for i, r in enumerate(self.rules)}
        return sorted((r for r in self.rules if matches(r)), key=lambda r: (r.priority, idx[id(r)]))


def load_mold(path: Path) -> Mold:
    return Mold.model_validate(yaml.safe_load(path.read_text()) or {})


def params_at(mold: Mold, when: datetime | None, overrides: dict[str, Any] | None = None
              ) -> dict[str, Any]:
    """Parameter values in force at `when` (the item's own time). For each param: the version
    with the latest effective_from <= when ('start' = always applies); none -> `value`.
    when=None -> only 'start' versions. Naive times take the other side's time zone."""
    out: dict[str, Any] = {}
    for p in mold.params:
        chosen: tuple[tuple, Any] | None = None   # ((0,) for 'start' | (1, time), value)
        for v in p.versions:
            if v.effective_from in ("start", "", None):
                rank: tuple = (0,)
            else:
                try:
                    key = datetime.fromisoformat(v.effective_from)
                except ValueError:
                    continue
                if when is None:
                    continue
                w = when
                if key.tzinfo is None and w.tzinfo is not None:
                    key = key.replace(tzinfo=w.tzinfo)
                elif key.tzinfo is not None and w.tzinfo is None:
                    w = w.replace(tzinfo=key.tzinfo)
                if key > w:
                    continue
                rank = (1, key)
            if chosen is None or rank[0] > chosen[0][0] or \
                    (rank[0] == chosen[0][0] and (rank[0] == 0 or rank[1] >= chosen[0][1])):
                chosen = (rank, v.value)
        val = chosen[1] if chosen is not None else p.value
        out[p.name] = val
    out.update(overrides or {})
    return out


# ------------------------------------------------------------------ references

def _walk_refs(o: Any, refs: dict[str, set[str]]) -> None:
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("fact", "param", "var", "calc") and isinstance(v, str):
                refs[k].add(v)
            elif k in ("reply", "note", "template", "hold_template", "subject_template",
                       "note_template") \
                    and isinstance(v, str):
                refs["template"].add(v)
            elif k in ("effect", "money") and isinstance(v, str):
                refs["effect"].add(v)
            _walk_refs(v, refs)
    elif isinstance(o, list):
        for v in o:
            _walk_refs(v, refs)


ACTION_KEYS = {"handoff", "reply", "note", "status", "money", "effect"}    # what the engine can run


def validate_mold(m: Mold, *, calc_names: set[str] | None = None,
                  template_names: set[str] | None = None,
                  profile_roles: set[str] | None = None) -> list[str]:
    issues: list[str] = []
    facts = {f.name for f in m.facts}
    params = {p.name for p in m.params}
    calcs = {c.name for c in m.calcs}
    effects = set(m.effects)
    seen_ids: set[str] = set()
    for r in m.rules:
        if r.id in seen_ids:
            issues.append(f"rule {r.id}: duplicate id")
        seen_ids.add(r.id)
        if not r.source and not (r.default and r.reason):
            issues.append(f"rule {r.id}: needs a source, or default: true with a reason")
        if not r.then:
            issues.append(f"rule {r.id}: no actions")
        for where, acts in (("then", r.then), ("on_unavailable", getattr(r, "on_unavailable", None) or [])):
            for a in acts:
                if not isinstance(a, dict) or not (set(a) & ACTION_KEYS):
                    issues.append(f"rule {r.id}: {where} has an unknown action "
                                  f"{sorted(a) if isinstance(a, dict) else a!r} (use one of "
                                  f"{', '.join(sorted(ACTION_KEYS))})")
    for f in m.facts:
        if f.type == "enum" and not f.values:
            issues.append(f"fact {f.name}: enum without values")
        if f.type not in ("enum", "bool", "id", "ids", "map"):
            issues.append(f"fact {f.name}: type {f.type!r} not allowed (enum/bool/id/ids/map only)")
    for p in m.params:
        if not p.source and not (p.default and p.reason):
            issues.append(f"param {p.name}: needs a source, or default: true with a reason")

    refs: dict[str, set[str]] = {k: set() for k in ("fact", "param", "var", "calc", "template",
                                                    "effect")}
    _walk_refs([r.model_dump(by_alias=True) for r in m.rules], refs)
    _walk_refs(m.derive, refs)
    if m.approvals:
        _walk_refs(m.approvals.model_dump(), refs)
        if m.approvals.param and m.approvals.param not in params:
            issues.append(f"approvals.param {m.approvals.param!r} is not a defined param")
        refs["effect"].add(m.approvals.effect)
    if m.handoff.note_template:
        refs["template"].add(m.handoff.note_template)
    refs["effect"] |= {e for e in (m.handoff.note_effect, m.handoff.status_effect, m.replies.effect) if e}
    for name in sorted(refs["fact"] - facts):
        issues.append(f"fact {name!r} is used but not defined")
    for name in sorted(refs["param"] - params):
        issues.append(f"param {name!r} is used but not defined")
    for name in sorted(refs["var"] - set(m.derive)):
        issues.append(f"var {name!r} is used but not derived")
    for name in sorted(refs["calc"] - calcs):
        issues.append(f"calc {name!r} is used but not declared in calcs")
    if calc_names is not None:
        for name in sorted(calcs - calc_names):
            issues.append(f"calc {name!r} is declared but not implemented")
    if template_names is not None:
        for name in sorted(refs["template"] - template_names):
            issues.append(f"template {name!r} is used but not defined")
    for name in sorted(refs["effect"] - effects):
        issues.append(f"effect {name!r} is used but not in the effects table")
    if profile_roles is not None:
        for name, e in sorted(m.effects.items()):
            if e.role not in profile_roles:
                issues.append(f"effect {name!r}: role {e.role!r} not offered by the world")
    for name in sorted(facts - refs["fact"]):
        issues.append(f"warn: fact {name!r} is defined but never used")

    for k in m.delivery_kinds:
        rules = m.rules_for(k.kind)
        if not rules:
            issues.append(f"kind {k.kind!r}: no rule handles it")
            continue
        for i, r in enumerate(rules):
            if r.when is None and not r.continue_ and i < len(rules) - 1:
                later = ", ".join(x.id for x in rules[i + 1:])
                hint = ("; rules with kind '*' run for EVERY kind: give each rule its own kind"
                        if any(x.kind == "*" for x in rules[i + 1:]) else "")
                issues.append(f"kind {k.kind!r}: rules after {r.id} are unreachable ({later}){hint}")
                break
        if rules[-1].when is not None:
            issues.append(f"warn: kind {k.kind!r}: no catch-all rule; unmatched items get the "
                          "safe action")
    return issues
