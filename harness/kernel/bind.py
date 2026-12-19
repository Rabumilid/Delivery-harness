"""Effect -> concrete tool call: argument binding, idempotency keys, schema validation."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from harness.kernel.manifest import TEXT_SOURCES, Binding
from harness.kernel.plan import Effect
from harness.kernel.rules import get_path


class BindError(Exception):
    pass


def idem_key(product: str, entity: str, line: str, action: str, policy_version: str,
             section: str = "") -> str:
    """{product}:{entity}:{line}:{action}:{policy_version}[:{section}]; never a request id."""
    k = f"{product}:{entity}:{line or '-'}:{action}:{policy_version}"
    return f"{k}:{section}" if section else k


def bind_args(b: Binding, e: Effect, *, product: str, entity: str, idem: str,
              snapshot: dict[str, Any], payload: dict[str, Any], now: datetime | None
              ) -> tuple[dict[str, Any], set[str]]:
    """Returns (args, names of args that carry template text)."""
    args: dict[str, Any] = {}
    text: set[str] = set()
    for name, src in b.args.items():
        if not (isinstance(src, str) and src.startswith("$")):
            args[name] = src
            continue
        key = src[1:]
        if key == "entity":
            val: Any = entity
        elif key == "line":
            val = e.line_id
        elif key == "idem":
            val = idem
        elif key == "product":
            val = product
        elif key == "now":
            val = now.isoformat() if now else None
        elif key.startswith("snap."):
            val = get_path(snapshot, key[5:].replace("{line}", e.line_id))
        elif key.startswith("payload."):
            val = get_path(payload, key[8:])
        else:
            pk = key[2:] if key.startswith("p.") else key
            if pk not in e.params:
                raise BindError(f"{e.action}: no value for {name} ({src})")
            val = e.params[pk]
        if val is None:
            raise BindError(f"{e.action}: {name} ({src}) is empty")
        if src in TEXT_SOURCES:
            text.add(name)
        args[name] = val
    return args, text


_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
          "array": list, "object": dict}


def coerce_numbers(args: dict[str, Any], tool_schema: dict[str, Any], skip: set[str] | None = None
                   ) -> dict[str, Any]:
    """A digit string for an integer argument (e.g. an enum fact value "2") becomes an int. Never used
    for money arguments (those must be integer cents computed by code)."""
    s = tool_schema.get("inputSchema") or tool_schema.get("input_schema") or tool_schema
    props = s.get("properties") or {}
    out = dict(args)
    for k, v in args.items():
        t = (props.get(k) or {}).get("type")
        if k not in (skip or set()) and t == "integer" and isinstance(v, str) and re.fullmatch(r"-?\d{1,9}", v.strip()):
            out[k] = int(v.strip())
    return out


def schema_errors(args: dict[str, Any], tool_schema: dict[str, Any]) -> list[str]:
    s = tool_schema.get("inputSchema") or tool_schema.get("input_schema") or tool_schema
    props = s.get("properties") or {}
    errs = [f"missing required {r}" for r in s.get("required") or [] if r not in args]
    for k, v in args.items():
        p = props.get(k)
        if p is None:
            if props and s.get("additionalProperties") is False:
                errs.append(f"unknown argument {k}")
            continue
        t = p.get("type")
        types = t if isinstance(t, list) else [t] if t else []
        ok = not types or any(
            isinstance(v, _TYPES[x]) and not (x in ("integer", "number") and isinstance(v, bool))
            for x in types if x in _TYPES) or ("null" in types and v is None)
        if not ok:
            errs.append(f"{k} should be {t}, got {type(v).__name__}")
        if "enum" in p and v not in p["enum"]:
            errs.append(f"{k}={v!r} not in {p['enum']}")
        if isinstance(v, str) and "pattern" in p and not re.search(p["pattern"], v):
            errs.append(f"{k} does not match the tool's pattern")
    return errs
