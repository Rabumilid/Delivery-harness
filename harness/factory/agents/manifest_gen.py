"""pack/manifest.yaml from the mold + world profile, by code (no model): read roles -> read tools,
effects -> write tools, tool arguments -> sources. The mold writer only supplies hints for
arguments these defaults cannot fill (literals such as a channel, or a snapshot path) and the
cap path of each money effect. The kernel re-checks the result against the real tool schemas."""
from __future__ import annotations

import re
from typing import Any

from harness.factory.profile.models import ToolProfile, WorldProfile
from harness.kernel.mold import Mold

LINE_ARG = re.compile(r"^(line|line_id|item|item_id|order_line_id|sku|position)$")
SUBJECT_ARG = re.compile(r"reason|subject|title|summary")


def _props(t: ToolProfile) -> tuple[list[str], list[str]]:
    s = t.input_schema or {}
    return list((s.get("properties") or {}).keys()), list(s.get("required") or t.required or [])


def _by_role(prof: WorldProfile, access: str) -> dict[str, list[ToolProfile]]:
    out: dict[str, list[ToolProfile]] = {}
    for t in prof.tools:
        if t.access == access:
            for r in t.roles:
                out.setdefault(r, []).append(t)
    return out


def _auto(arg: str, t: ToolProfile, role: str, money: bool, entities: set[str],
          alias_entity: dict[str, str], fields: set[tuple[str, str]], approval: bool = False) -> str | None:
    if arg == t.idempotency_arg:
        return "$idem"
    if arg in t.money_args:
        return "$amount"
    if money and LINE_ARG.match(arg):
        return "$line"
    ent = t.id_args.get(arg)
    if ent:
        if ent in entities:
            return "$entity"
        for alias, aent in alias_entity.items():     # the id sits in a gathered record
            if (aent, arg) in fields:
                return f"$snap.{alias}.{arg}"
        for alias, aent in alias_entity.items():
            if aent == ent and (aent, "id") in fields:
                return f"$snap.{alias}.id"
        return None
    if arg in t.text_args:
        return "$subject" if (approval or role.startswith("approval.")) and SUBJECT_ARG.search(arg) \
            else "$body"
    if "status" in arg and arg in t.enum_args:
        return "$status"
    return None


def build_manifest(mold: Mold, prof: WorldProfile, hints: dict[str, dict[str, Any]] | None = None,
                   caps: dict[str, str] | None = None) -> tuple[dict[str, Any], list[str]]:
    reads_by, writes_by = _by_role(prof, "read"), _by_role(prof, "write")
    fields = {(f.entity, f.path) for f in prof.schema_map}
    man_tools: dict[str, Any] = {}
    reads: dict[str, Any] = {}
    bindings: dict[str, Any] = {}
    issues: list[str] = []
    gathers = [g for k in mold.delivery_kinds for g in k.gather] + \
        [g for j in mold.schedule_jobs for g in (j.get("gather") or [])]
    alias_entity: dict[str, str] = {}
    for g in gathers:
        role = str(g.get("role") or "")
        if g.get("as") and role:
            alias_entity.setdefault(str(g["as"]), role.split(".", 1)[-1])
        if not role or role in reads:
            continue
        cands = reads_by.get(role) or []
        if not cands:
            issues.append(f"gather role {role} is not offered by any world read tool")
            continue
        t = cands[0]
        listy = t.verb.startswith(("list", "find", "search")) or role.startswith(("search.", "list."))
        reads[role] = {"tool": t.name, "expect": "list" if listy else "object"}
        man_tools[t.name] = {"access": "read"}
    entities = {k.entity for k in mold.delivery_kinds if k.entity}
    for name, e in mold.effects.items():
        cands = writes_by.get(e.role) or []
        if not cands:
            issues.append(f"effect {name}: role {e.role} is not offered by any world write tool")
            continue
        t = cands[0]
        approval = bool(mold.approvals and name == mold.approvals.effect)
        money = bool(t.money or e.money) and not approval     # asking moves no money
        hint = dict((hints or {}).get(name) or {})
        props, required = _props(t)
        args: dict[str, Any] = {}
        for a in props:
            if a in hint:
                args[a] = hint[a]
                continue
            src = _auto(a, t, e.role, money, entities, alias_entity, fields, approval)
            if src is not None:
                args[a] = src
            elif a in required:
                issues.append(f"effect {name}: cannot bind required argument {a} of {t.name}; "
                              f"give bind.{name}.{a} (a $source or a literal)")
        b: dict[str, Any] = {"tool": t.name, "args": args}
        if money:
            cap = (caps or {}).get(name)
            if cap:
                b["cap"] = cap
            else:
                issues.append(f"money effect {name} needs caps.{name}: the snapshot path holding the "
                              "most it may move ({line} = line id)")
        man_tools[t.name] = {"access": "write", "money": money, "irreversible": bool(t.irreversible)}
        bindings[name] = b
    return {"tools": man_tools, "reads": reads, "bindings": bindings}, issues
