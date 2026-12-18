"""Schema map: flatten observed read responses into entity.field -> tool.path entries with types.

Types: id, iso_date, iso_datetime, int_cents, decimal_money, int, number, bool, enum, email,
text, list, object. Collections keyed by ids ({"L1": {...}, "L2": {...}}) become `[*]`.
Examples are kept only for non-personal types (ids, dates, enums, numbers, bools).
"""
from __future__ import annotations

import re
from typing import Any

from harness.factory.profile.models import FieldInfo, Observation, ToolProfile

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
_IDVAL = re.compile(r"^[A-Za-z]{1,6}[-_][A-Za-z0-9-]{1,24}$|^[A-Z]{1,4}\d{1,8}$")
_MONEY_NAME = re.compile(r"(amount|paid|price|total|remaining|refunded|credited|fee|cost|"
                         r"balance|cents|subtotal|tax|charge|payout|deposit)", re.I)
_CONCEPTS = [
    (re.compile(r"deliver", re.I), "delivered_at"),
    (re.compile(r"(^|_)created", re.I), "created_at"),
    (re.compile(r"(^|_)updated", re.I), "updated_at"),
    (re.compile(r"(^|_)due", re.I), "due_at"),
    (re.compile(r"(^|_)(start|begins?)", re.I), "starts_at"),
    (re.compile(r"(^|_)(end|ends)", re.I), "ends_at"),
    (re.compile(r"^customer(_id)?$", re.I), "customer_id"),
    (re.compile(r"email", re.I), "email"),
    (re.compile(r"(^|_)status$", re.I), "status"),
]
_PERSONAL = {"email", "text"}
_ENUM_NAME = re.compile(r"(status|state|type|kind|channel|category|reason|priority|tier|level|"
                        r"mode|decision|outcome)$", re.I)
_MAX_ENUM = 8


def _is_id_map(d: dict) -> bool:
    """{key: {..., "<x>id": key, ...}} (each value names its own key), or id-like keys with
    same-shaped dict values."""
    if len(d) < 1 or not all(isinstance(v, dict) for v in d.values()):
        return False
    if all(any(k2.endswith("id") and v2 == k for k2, v2 in v.items()) for k, v in d.items()):
        return True
    return len(d) >= 2 and all(_IDVAL.match(k) or re.match(r"^[A-Za-z]?\d+$", k) for k in d) \
        and len({frozenset(v) for v in d.values()}) == 1


def _flatten(o: Any, prefix: str, out: dict[str, list[Any]]) -> None:
    if isinstance(o, dict):
        if prefix and _is_id_map(o):
            for v in o.values():
                _flatten(v, f"{prefix}[*]", out)
            out.setdefault(f"{prefix}[*]", [])  # mark the collection
            out.setdefault(f"__map__{prefix}", []).append(True)
            return
        for k, v in o.items():
            _flatten(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(o, list):
        if o and all(isinstance(x, dict) for x in o):
            for x in o:
                _flatten(x, f"{prefix}[*]", out)
        else:
            out.setdefault(prefix, []).append(o)
    else:
        out.setdefault(prefix, []).append(o)


def _infer(path: str, values: list[Any]) -> str:
    leaf = re.sub(r"\[\*\]", "", path.rsplit(".", 1)[-1])
    vals = [v for v in values if v is not None]
    if not vals:
        return "unknown"
    if all(isinstance(v, bool) for v in vals):
        return "bool"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
        return "int_cents" if _MONEY_NAME.search(leaf) else "int"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        return "decimal_money" if _MONEY_NAME.search(leaf) else "number"
    if all(isinstance(v, list) for v in vals):
        return "list"
    if all(isinstance(v, str) for v in vals):
        if all(_DATE.match(v) for v in vals if v):
            return "iso_date" if any(vals) else "unknown"
        if all(_DATETIME.match(v) for v in vals if v) and any(vals):
            return "iso_datetime"
        if all(_EMAIL.match(v) for v in vals if v) and any(vals):
            return "email"
        if leaf == "id" or leaf.endswith("_id") or (vals and all(_IDVAL.match(v) for v in vals if v)
                                                    and any(vals)):
            return "id"
        distinct = {v for v in vals}
        enumish_name = bool(_ENUM_NAME.search(leaf))
        repeated = len(vals) >= 2 * len(distinct)
        if len(distinct) <= _MAX_ENUM and (enumish_name or repeated) and \
                all(len(v) <= 32 and " " not in v.strip() for v in distinct):
            return "enum"
        return "text"
    return "mixed"


def _entity_root(resp: Any, entity: str) -> tuple[Any, str]:
    """A response shaped {<entity>: {...}} is unwrapped to its body."""
    if isinstance(resp, dict) and len(resp) == 1:
        (k, v), = resp.items()
        if isinstance(v, dict) and (not entity or k == entity or k.rstrip("s") == entity):
            return v, k
    return resp, ""


def build_schema_map(observations: list[Observation], tools: list[ToolProfile]) -> list[FieldInfo]:
    by_tool = {t.name: t for t in tools}
    acc: dict[tuple[str, str, str], list[Any]] = {}
    seen: dict[tuple[str, str, str], int] = {}
    for ob in observations:
        t = by_tool.get(ob.tool)
        if not t or t.access != "read":
            continue
        root, _ = _entity_root(ob.response, t.entity)
        flat: dict[str, list[Any]] = {}
        _flatten(root, "", flat)
        for path, vals in flat.items():
            if path.startswith("__map__") or not path:
                continue
            key = (t.entity or t.name, path, t.name)
            acc.setdefault(key, []).extend(vals)
            seen[key] = seen.get(key, 0) + 1
    out: list[FieldInfo] = []
    for (entity, path, tool), vals in sorted(acc.items()):
        typ = _infer(path, vals) if vals else "collection"
        leaf = re.sub(r"\[\*\]", "", path.rsplit(".", 1)[-1])
        concept = next((c for pat, c in _CONCEPTS if pat.search(leaf)), None)
        if concept in ("delivered_at", "created_at", "updated_at", "due_at", "starts_at",
                       "ends_at") and typ not in ("iso_date", "iso_datetime"):
            concept = None
        examples: list[Any] = []
        if typ not in _PERSONAL and typ not in ("list", "mixed", "collection"):
            for v in vals:
                if v not in examples and v is not None:
                    examples.append(v)
                if len(examples) >= 3:
                    break
        out.append(FieldInfo(entity=entity, path=path, type=typ, tool=tool, concept=concept,
                             examples=examples, seen=seen[(entity, path, tool)]))
    return out
