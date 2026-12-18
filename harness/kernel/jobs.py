"""Schedule jobs (work that is not a customer message). A job is declared in the mold:

    schedule_jobs:
      - {name: daily_summary, kind: schedule.daily_summary, handler: daily_summary, period: day,
         gather: [{role: search.thing, args: {...}, as: open}]}

and implemented in pack/jobs.py as a PURE function `handler(view) -> list[dict | Effect]`, each dict
{effect: <mold effect name>, line: "-", args: {...}}. Text args must come from view.render (templates).
Idempotent per (job, period). Schedule jobs never move money (kernel guard)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from harness.kernel.plan import Effect, money
from harness.kernel.rules import _FMT, get_path


def period_key(period: str, now: datetime, payload: dict[str, Any]) -> str:
    explicit = payload.get("period") or payload.get("period_key")
    if isinstance(explicit, str) and explicit:
        return explicit
    if period == "week":
        y, w, _ = now.isocalendar()
        return f"{y}-W{w:02d}"
    if period == "run":
        return "run"
    return now.date().isoformat()


def period_bounds(period: str, now: datetime) -> tuple[str, str]:
    """[since, until) as ISO dates for history selection."""
    d = now.date()
    if period == "week":
        start = d - timedelta(days=d.weekday())
        return start.isoformat(), (start + timedelta(days=7)).isoformat()
    if period == "run":
        return "", ""
    return d.isoformat(), (d + timedelta(days=1)).isoformat()


@dataclass
class JobView:
    name: str
    now: datetime
    period: str
    params: dict[str, Any]
    snapshot: dict[str, Any]
    history: list[dict[str, Any]] = field(default_factory=list)   # this product's decisions
    templates: dict[str, str] = field(default_factory=dict)
    sign_off: str = ""

    def path(self, p: str) -> Any:
        return get_path(self.snapshot, p)

    def money(self, cents: int) -> str:
        return money(cents)

    def render(self, template: str, sign: bool = False, **vars: Any) -> str:
        if template not in self.templates:
            raise KeyError(f"unknown template {template}")
        text = _FMT.vformat(self.templates[template], (), {**self.params, **vars}).strip()
        return f"{text}\n\n{self.sign_off}" if sign and self.sign_off else text


def history_rows(memos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Decision memos -> small typed rows for jobs (no customer text, no plan internals)."""
    rows = []
    for m in memos:
        bundle = m.get("plan") or {}
        plan = bundle.get("plan", bundle)
        moved = {}
        for e in (plan.get("effects") or []) + (plan.get("after_approval") or []
                                                 if bundle.get("approved") else []):
            amt = (e.get("params") or {}).get("amount")
            if isinstance(amt, int) and not isinstance(amt, bool) and e.get("role", "").startswith("money."):
                moved[e["action"]] = moved.get(e["action"], 0) + amt
        rows.append({"entity": m["entity"], "kind": m["kind"], "state": m["state"],
                     "status": m["status"], "rule_id": m.get("rule_id") or "",
                     "policy_version": m.get("policy_version") or "", "at": m.get("vtime") or "",
                     "money": moved})
    return rows


def to_effects(items: list[Any], mold: Any) -> list[Effect]:
    out: list[Effect] = []
    for it in items or []:
        if isinstance(it, Effect):
            out.append(it)
            continue
        name = str(it["effect"])
        role = mold.effects[name].role if name in mold.effects else ""
        out.append(Effect(name, str(it.get("line", "-")), dict(it.get("args") or {}), role))
    return out
