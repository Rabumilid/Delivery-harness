"""Helpers for a pack's own unit tests: build the same read-only views the kernel gives calcs and
schedule-job handlers, without a world or a mold.

    from harness.kernel.testing import calc_view, job_view
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from harness.kernel.calcs import CalcRegistry
from harness.kernel.jobs import JobView
from harness.kernel.mold import Mold
from harness.kernel.rules import CalcView, Ctx


def _dt(v: Any) -> datetime:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, str) and v:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def calc_view(snapshot: dict[str, Any] | None = None, facts: dict[str, Any] | None = None,
              params: dict[str, Any] | None = None, vars: dict[str, Any] | None = None,
              now: Any = None, calcs: dict[str, Callable[[Any], Any]] | None = None) -> CalcView:
    mold = Mold(derive={k: {"lit": v} for k, v in (vars or {}).items()})
    reg = CalcRegistry()
    for name, fn in (calcs or {}).items():
        reg.register(name)(fn)
    return CalcView(Ctx(mold, reg, dict(facts or {}), dict(snapshot or {}), dict(params or {}), _dt(now)))


def job_view(history: list[dict[str, Any]] | None = None, params: dict[str, Any] | None = None,
             templates: dict[str, str] | None = None, period: str = "2026-01-01", now: Any = None,
             snapshot: dict[str, Any] | None = None, name: str = "job", sign_off: str = "") -> JobView:
    return JobView(name=name, now=_dt(now), period=period, params=dict(params or {}),
                   snapshot=dict(snapshot or {}), history=list(history or []),
                   templates=dict(templates or {}), sign_off=sign_off)
