"""Calc registry: named pure functions a pack provides (amounts in integer cents).

    calcs = CalcRegistry()
    @calcs.register("refund_amount")
    def refund_amount(c): ...      # c: CalcView (facts, snapshot paths, params, vars, now)
"""
from __future__ import annotations

from typing import Any, Callable


class CalcError(Exception):
    pass


class CalcRegistry:
    def __init__(self) -> None:
        self.fns: dict[str, Callable[[Any], Any]] = {}

    def register(self, name: str) -> Callable:
        def deco(fn: Callable[[Any], Any]) -> Callable[[Any], Any]:
            if name in self.fns:
                raise ValueError(f"calc {name!r} registered twice")
            self.fns[name] = fn
            return fn
        return deco

    def names(self) -> set[str]:
        return set(self.fns)

    def call(self, name: str, view: Any) -> Any:
        if name not in self.fns:
            raise CalcError(f"calc {name!r} is not implemented")
        try:
            return self.fns[name](view)
        except CalcError:
            raise
        except Exception as e:  # a calc bug or missing data -> safe action, never a guess
            raise CalcError(f"calc {name!r} failed: {type(e).__name__}: {e}") from e
