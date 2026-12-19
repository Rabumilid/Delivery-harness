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
# D79: a required descriptive argument nobody bound (the mold writer gave no source, the rules do not
# pass it, the schema pins nothing) gets the effect's own name as a MARKED default ("warn: default").
DESCRIPTIVE_ARG = re.compile(r"reason|code|note|memo|descr|comment|category|label|tag")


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


FIXED_SOURCES = {"entity", "line", "idem", "product", "now", "body", "subject", "amount", "status"}


def _rule_args(mold: Mold) -> dict[str, set[str]]:
    """Effect parameters the rules pass ({effect, args}): bound as $<arg>."""
    out: dict[str, set[str]] = {}

    def walk(acts: Any) -> None:
        for a in acts or []:
            if isinstance(a, dict):
                if a.get("effect") and isinstance(a.get("args"), dict):
                    out.setdefault(str(a["effect"]), set()).update(str(k) for k in a["args"])
                if isinstance(a.get("each"), dict):
                    walk([a["each"]])
    for r in mold.rules:
        walk(r.then)
    for j in mold.schedule_jobs:
        walk(j.get("then") if isinstance(j, dict) else None)
    if mold.handoff.status_effect:
        out.setdefault(mold.handoff.status_effect, set()).add("status")
    return out


_DATED = object()          # a parameter with dated versions: never frozen into a literal


def _param_literal(name: str, params: Any) -> Any:
    """The value of a plain (undated) parameter, for a tool argument no rule passes (e.g. a channel)."""
    if isinstance(params, dict) and name in params and params[name] is not _DATED:
        return params[name]
    return None


def _lit(v: str) -> Any:
    return int(v) if v.lstrip("-").isdigit() else v


def _fix_hint(arg: str, src: Any, given: set[str], params: Any) -> Any:
    """A model-written source the kernel cannot read ($param.x, $snapshot.x, ${x}, $lit.x) is mapped to
    one it can, or dropped (None) so the default sources apply."""
    if isinstance(src, dict):                     # {"literal": v} / {"path": p} / {"param": x}
        if len(src) == 1 and next(iter(src)) in ("lit", "literal", "value", "const", "constant", "string"):
            return next(iter(src.values()))
        if isinstance(src.get("path"), str):
            return _fix_hint(arg, "$snap." + src["path"].removeprefix("snap."), given, params)
        if isinstance(src.get("param"), str):
            return f"${arg}" if arg in given else _param_literal(src["param"], params)
        return None
    if isinstance(src, list):
        return None
    if isinstance(src, str) and "$" in src and not src.startswith("$"):
        return None                                # text with a $source inside: templates do that
    if not (isinstance(src, str) and src.startswith("$")):
        return src
    key = src[1:].strip("{}")
    for pre in ("lit.", "literal.", "const.", "value.", "lit:", "literal:", "const:", "value:"):
        if key.startswith(pre):
            return _lit(key[len(pre):])
    for pre, to in (("snapshot.", "snap."), ("snap.", "snap."), ("payload.", "payload.")):
        if key.startswith(pre):
            rest = key[len(pre):]
            return f"${to}{rest}" if rest else None
    if key.startswith(("p.", "params.", "param.")):
        key = key.split(".", 1)[1]
        if arg in given:
            return f"${arg}"
        return _param_literal(key, params)
    if key in FIXED_SOURCES or key in given:
        return f"${key}"
    if key in params and arg in given:
        return f"${arg}"
    return None


def _cap_path(v: Any) -> str:
    """caps.<effect> as a plain snapshot path: "$snap.x.y", {"path": "x.y"}, {"max_cents": {"path": ..}},
    {"line": "$payload.line", "amount": "$snap.x.y"} -> "x.y" (the first value that is a snapshot path)."""
    if isinstance(v, dict):
        for k in v:                                    # {"snap.x.y": {...}}: the path given as the key
            if isinstance(k, str) and k.startswith(("$snap.", "$snapshot.", "snap.", "snapshot.")):
                return _cap_path(k)
        keys = sorted(v, key=lambda k: (k not in ("path", "cap", "max", "max_cents", "amount", "limit"), str(k)))
        for k in keys:
            if k in ("line", "line_id", "lines"):      # names the line, not the most it may move
                continue
            p = _cap_path(v[k])
            if p:
                return p
        return ""
    if not isinstance(v, str):
        return ""
    v = v.strip()
    for pre in ("$snap.", "$snapshot.", "snap.", "snapshot."):
        if v.startswith(pre):
            return v[len(pre):]
    return "" if v.startswith("$") or not v else v


def _schema_literal(t: ToolProfile, arg: str) -> Any:
    """A required argument the tool schema pins down (one enum value or a default)."""
    spec = ((t.input_schema or {}).get("properties") or {}).get(arg) or {}
    if isinstance(spec.get("enum"), list) and len(spec["enum"]) == 1:
        return spec["enum"][0]
    return spec.get("default")


def _descriptive_default(t: ToolProfile, arg: str, effect: str) -> str | None:
    """D79 marked default for a required descriptive string argument: the effect's name, or the one
    enum value that names the effect. None when the schema does not allow such a value."""
    if not DESCRIPTIVE_ARG.search(arg.lower()):
        return None
    spec = ((t.input_schema or {}).get("properties") or {}).get(arg) or {}
    if spec.get("type") not in (None, "string"):
        return None
    enum = spec.get("enum")
    if isinstance(enum, list):
        hits = [v for v in enum if isinstance(v, str) and (v.lower() == effect.lower()
                                                            or effect.lower() in v.lower())]
        return hits[0] if len(hits) == 1 else None
    if spec.get("pattern") and not re.fullmatch(str(spec["pattern"]), effect):
        return None
    return effect


def _auto(arg: str, t: ToolProfile, role: str, money: bool, entities: set[str],
          alias_entity: dict[str, str], fields: set[tuple[str, str]], approval: bool = False) -> str | None:
    if arg == t.idempotency_arg:
        return "$idem"
    if arg in t.money_args:
        return "$amount"
    if money and LINE_ARG.match(arg):
        return "$line"
    if (approval or role.startswith("approval.")) and SUBJECT_ARG.search(arg) and arg in t.text_args:
        return "$subject"                      # the approval's rendered subject (also when it looks like an id)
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
    supplied = _rule_args(mold)
    pnames = {p.name: (_DATED if getattr(p, "versions", None) else p.value) for p in mold.params}
    for name, e in mold.effects.items():
        cands = writes_by.get(e.role) or []
        if not cands:
            issues.append(f"effect {name}: role {e.role} is not offered by any world write tool")
            continue
        t = cands[0]
        approval = bool(mold.approvals and name == mold.approvals.effect)
        money = bool(t.money or e.money) and not approval     # asking moves no money
        given = supplied.get(name, set())
        raw = dict((hints or {}).get(t.name) or {}) if name != t.name else {}     # keyed by tool name
        raw.update(dict((hints or {}).get(name) or {}))
        hint = {a: _fix_hint(a, v, given, pnames) for a, v in raw.items()}
        props, required = _props(t)
        args: dict[str, Any] = {}
        for a in props:
            if a in given and a not in (t.idempotency_arg,) and a not in t.money_args:
                args[a] = f"${a}"              # the rule passes this argument itself: it wins
                continue
            no_body = (money or approval) and name not in (mold.replies.effect, mold.handoff.note_effect)
            if hint.get(a) is not None and not (no_body and hint[a] == "$body"):
                args[a] = hint[a]
                continue
            src = _auto(a, t, e.role, money, entities, alias_entity, fields, approval)
            if src == "$body" and no_body:
                src = None                     # money moves and approval asks never carry a $body
            if src is None and a in given:
                src = f"${a}"
            if src is None and a in required:
                src = _schema_literal(t, a)
            if src is None and a in required:
                src = _descriptive_default(t, a, name)
                if src is not None:
                    issues.append(f"warn: default: effect {name}: required argument {a} of {t.name} "
                                  f"has no source; set to {src!r} (D79 marked default, check it)")
            if src is not None:
                args[a] = src
            elif a in required:
                issues.append(f"effect {name}: cannot bind required argument {a} of {t.name}; "
                              f"give bind.{name}.{a} (a $source or a literal)")
        b: dict[str, Any] = {"tool": t.name, "args": args}
        if money:
            cap = _cap_path((caps or {}).get(name))
            if cap:
                b["cap"] = cap
            else:
                issues.append(f"money effect {name} needs caps.{name}: the snapshot path holding the "
                              "most it may move ({line} = line id)")
        man_tools[t.name] = {"access": "write", "money": money, "irreversible": bool(t.irreversible)}
        bindings[name] = b
    return {"tools": man_tools, "reads": reads, "bindings": bindings}, issues
