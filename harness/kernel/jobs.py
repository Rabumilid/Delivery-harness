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

    def items(self, p: str) -> list[Any]:
        """A gathered list (or [] when missing / not a list)."""
        v = self.path(p)
        return v if isinstance(v, list) else []

    @staticmethod
    def count_by(items: list[Any], key: str) -> dict[str, int]:
        """{value of item[key] (dotted path): count}, sorted by key, for report lines."""
        out: dict[str, int] = {}
        for it in items or []:
            k = get_path(it, key) if isinstance(it, dict) else None
            out[str(k)] = out.get(str(k), 0) + 1
        return dict(sorted(out.items()))

    @staticmethod
    def sum_by(items: list[Any], key: str, value: str) -> dict[str, int | float]:
        """{value of item[key]: sum of item[value]} (numbers only), sorted by key."""
        out: dict[str, int | float] = {}
        for it in items or []:
            if not isinstance(it, dict):
                continue
            v = get_path(it, value)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                k = str(get_path(it, key))
                out[k] = out.get(k, 0) + v
        return dict(sorted(out.items()))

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
