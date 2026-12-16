"""Policy versions as dated data. Selected by the ticket's time, never by the serving version."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from typing import Any

import yaml

from harness import config, store

MOLD = config.ROOT / "mold" / "halden-trail.yaml"


@dataclass(frozen=True)
class Policy:
    version: str = "v1"
    effective_from: str = ""            # ISO datetime; "" = always
    full_refund_days: int = 30
    credit_days: int = 60
    defect_days: int = 365
    label_fee_cents: int = 800
    missing_parts_pct: int = 15
    approval_limit_cents: int = 25000
    max_returns_90d: int = 3
    late_credit_bonus_pct: int = 0
    holiday_window: tuple[str, str] | None = None   # ("11-15", "12-31") month-day, inclusive
    holiday_full_refund_days: int | None = None

    def refund_days_for(self, delivered: date) -> int:
        if self.holiday_window and self.holiday_full_refund_days:
            start, end = self.holiday_window
            md = f"{delivered.month:02d}-{delivered.day:02d}"
            if start <= md <= end:
                return self.holiday_full_refund_days
        return self.full_refund_days


def _mold() -> dict[str, Any]:
    return yaml.safe_load(MOLD.read_text())


def v1() -> Policy:
    m = _mold()["policy_v1"]
    hw = m.get("holiday_window")
    return Policy(version="v1", **{k: v for k, v in m.items() if k != "holiday_window"},
                  holiday_window=tuple(hw) if hw else None)


def parse_change(request_text: str) -> tuple[dict[str, Any], list[str]]:
    """v2 parameters from the change order text; (params, fields that fell back)."""
    fb = _mold()["policy_v2_fallback"]
    t = request_text or ""
    out: dict[str, Any] = {}
    fallback: list[str] = []
    days = [int(x) for x in re.findall(r"(\d{1,3})\s*days?", t, re.I)]
    m = max(days) if days else None  # the holiday window is the longer one ("others keep 30")
    out["holiday_full_refund_days"] = m if m else fb["holiday_full_refund_days"]
    if not m:
        fallback.append("holiday_full_refund_days")
    months = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
              "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    mw = re.search(r"(?:(\d{1,2})\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
                   r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s*(\d{1,2}))"
                   r"\s*(?:-|–|to|through|until)\s*"
                   r"(?:(\d{1,2})\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
                   r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s*(\d{1,2}))", t, re.I)
    if mw:
        g = mw.groups()
        d1, m1 = (g[0], g[1]) if g[0] else (g[3], g[2])
        d2, m2 = (g[4], g[5]) if g[4] else (g[7], g[6])
        out["holiday_window"] = (f"{months[m1.lower()[:3]]:02d}-{int(d1):02d}",
                                 f"{months[m2.lower()[:3]]:02d}-{int(d2):02d}")
    else:
        out["holiday_window"] = tuple(fb["holiday_window"])
        fallback.append("holiday_window")
    mb = re.search(r"\+?\s*(\d{1,2})\s*%", t)
    out["late_credit_bonus_pct"] = int(mb.group(1)) if mb else fb["late_credit_bonus_pct"]
    if not mb:
        fallback.append("late_credit_bonus_pct")
    ml = re.search(r"(?:approval|approve)[^$]{0,80}\$\s*(\d{2,5})(?:\.(\d{2}))?", t, re.I) or \
        re.search(r"\$\s*(\d{2,5})(?:\.(\d{2}))?[^.]{0,60}approv", t, re.I)
    if ml:
        out["approval_limit_cents"] = int(ml.group(1)) * 100 + int(ml.group(2) or 0)
    else:
        out["approval_limit_cents"] = fb["approval_limit_cents"]
        fallback.append("approval_limit_cents")
    return out, fallback


def save_v2(product_id: str, effective_from: str, request_text: str) -> tuple[Policy, list[str]]:
    params, fallback = parse_change(request_text)
    p = replace(v1(), version="v2", effective_from=effective_from, **params)
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO policy_versions VALUES (?,?,?,?,?)",
                  (product_id, "v2", effective_from, json.dumps(asdict(p)),
                   "change order" + (f" (fallback: {', '.join(fallback)})" if fallback else "")))
    return p, fallback


def versions_for(product_id: str) -> list[Policy]:
    out = [v1()]
    for r in store.query("SELECT params_json FROM policy_versions WHERE product_id=? "
                         "ORDER BY effective_from", (product_id,)):
        d = json.loads(r["params_json"])
        if d.get("holiday_window"):
            d["holiday_window"] = tuple(d["holiday_window"])
        out.append(Policy(**d))
    return out


def select(policies: list[Policy], ticket_time: datetime) -> Policy:
    """The latest policy whose effective_from is <= the ticket's time."""
    chosen = policies[0]
    for p in policies[1:]:
        if p.effective_from and datetime.fromisoformat(p.effective_from) <= ticket_time:
            chosen = p
    return chosen
