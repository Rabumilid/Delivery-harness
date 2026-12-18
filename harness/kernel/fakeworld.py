"""Generic fake world for kernel tests and the gate. Read tools answer from fixtures; write tools are
recorded as effects and honour idempotency keys (a repeated key returns the first result and is not
recorded again). Failures can be injected per tool."""
from __future__ import annotations

import copy
from typing import Any, Callable

from harness.world import WorldError


def _subset(want: dict[str, Any], got: dict[str, Any]) -> bool:
    return all(got.get(k) == v for k, v in want.items())


class FakeWorld:
    """tools: list of MCP tool dicts (name, inputSchema). data[tool] is one of:
       - a callable(args) -> result (may raise WorldError)
       - a list of {"args": {...}, "result": ...} matched by subset (first match wins)
       - any other value: returned for every call.
    writes: tool names treated as writes (default: tools with an idempotency-like argument or
    whose data is missing). fail[tool] = n: first n calls raise a retryable 503; down: always 503."""

    def __init__(self, tools: list[dict[str, Any]], data: dict[str, Any] | None = None, *,
                 writes: set[str] | None = None, fail: dict[str, int] | None = None,
                 down: set[str] | None = None):
        self.tools = {t["name"]: t for t in tools}
        self.data = data or {}
        self.writes = set(writes or ())
        self.fail = dict(fail or {})
        self.down = set(down or ())
        self.calls: list[dict[str, Any]] = []
        self.effects: list[dict[str, Any]] = []
        self._by_key: dict[tuple[str, str], Any] = {}
        self._n = 0

    def _idem_arg(self, tool: str) -> str | None:
        s = self.tools.get(tool, {}).get("inputSchema") or {}
        return next((p for p in (s.get("properties") or {}) if "idempotency" in p.lower()), None)

    async def call(self, tool: str, args: dict[str, Any] | None = None, **_: Any) -> Any:
        args = dict(args or {})
        self.calls.append({"tool": tool, "args": copy.deepcopy(args)})
        if tool not in self.tools:
            raise WorldError(tool, "unknown tool", retryable=False)
        if tool in self.down:
            raise WorldError(tool, "503 service unavailable", retryable=True)
        if self.fail.get(tool, 0) > 0:
            self.fail[tool] -= 1
            raise WorldError(tool, "503 service unavailable", retryable=True)
        if tool in self.writes:
            ia = self._idem_arg(tool)
            if ia and args.get(ia) and (tool, str(args[ia])) in self._by_key:
                return self._by_key[(tool, str(args[ia]))]
            res = self._answer(tool, args, write=True)
            self.effects.append({"tool": tool, "args": copy.deepcopy(args), "result": res})
            if ia and args.get(ia):
                self._by_key[(tool, str(args[ia]))] = res
            return res
        return self._answer(tool, args, write=False)

    def _answer(self, tool: str, args: dict[str, Any], write: bool) -> Any:
        d = self.data.get(tool)
        if callable(d):
            return d(args)
        if isinstance(d, list) and all(isinstance(x, dict) and "args" in x for x in d):
            for x in d:
                if _subset(x["args"], args):
                    return copy.deepcopy(x["result"])
            raise WorldError(tool, "not found", retryable=False)
        if d is not None:
            return copy.deepcopy(d)
        if write:
            self._n += 1
            return {"ok": True, "id": f"{tool}-{self._n}"}
        raise WorldError(tool, "not found", retryable=False)

    def effects_for(self, tool: str, **match: Any) -> list[dict[str, Any]]:
        return [e for e in self.effects if e["tool"] == tool and _subset(match, e["args"])]


def counter(prefix: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    n = {"i": 0}

    def f(args: dict[str, Any]) -> dict[str, Any]:
        n["i"] += 1
        return {f"{prefix}_id": f"{prefix}-{n['i']}"}
    return f
