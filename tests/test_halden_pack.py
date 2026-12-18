"""Halden pack through the kernel: the mold validates, and the engine matches the legacy
hand-written decide() on a grid of tickets, orders, days, return counts and policy versions."""
import itertools
import re
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import app.decide as new
import app.decide_legacy as old
from app.extract import extract
from app.policy import v1

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=ET)
V1 = v1()
V2 = replace(V1, version="v2", effective_from="2026-12-14T12:00:00-05:00",
             approval_limit_cents=15000, late_credit_bonus_pct=10,
             holiday_window=("11-15", "12-31"), holiday_full_refund_days=45)

TEXTS = [
    "Unused tent, refund.", "The tent arrived damaged.", "Wrong item sent, I ordered a tent.",
    "My tent is defective, the zip broke.",
    "My tent is defective. I don't want a replacement, refund please.",
    "I want store credit for the unused tent.", "I'd like an exchange for the unused tent.",
    "It was a gift, the tent is unused.", "Used the tent twice, want a refund.",
    "Hello, about my order.", "Unused tent, but missing the poles.",
    "I burned my hand on the stove.", "My lawyer will hear about this tent.",
    "I filed a chargeback for the tent.", "Returning just the pan, keeping the rest. Unused.",
    "Unused tent and unused lantern, refund both.",
]


def _orders(mod):
    L, K, O = mod.Line, mod.KitPart, mod.Order

    def o(lines, days, **kw):
        return O("HT-1", lines, NOW.date() - timedelta(days=days), email="pat@example.com", **kw)
    out = []
    for paid, days in itertools.product((17200, 25000, 25001, 41200, 900),
                                        (0, 5, 30, 31, 45, 60, 61, 400)):
        out.append(o([L("L1", "Ridgeline Tent", paid, paid)], days))
    for days in (5, 40):
        out.append(o([L("L1", "Ridgeline Tent", 17200, 17200, final_sale=True)], days))
        out.append(o([L("L1", "Ridgeline Tent", 9000, 9000)], days, gift=True))
        out.append(o([L("L1", "Ridgeline Tent", 9000, 9000)], days, dispute_open=True))
        out.append(o([L("L1", "Ridgeline Tent", 5800, 5800), L("L2", "Lantern", 10000, 10000)],
                     days))
        out.append(o([L("L1", "Camp Stove Kit", 9999, 12000,
                        kit_parts=[K("P1", "Pan", 3000), K("P2", "Burner", 4000),
                                   K("P3", "Windscreen", 5000)])], days))
        out.append(o([L("L1", "Ridgeline Tent", 30000, 30000, refunded=10000, remaining=20000)],
                     days, shipping_fee=995, shipping_line_id="SHIP"))
    return out


def _norm(p):
    def effs(xs):
        return sorted(tuple(map(str, (e.action, e.line_id, e.params.get("amount"),
                                      e.params.get("free"), e.params.get("status")))) for e in xs)

    def monies(xs):
        return sorted(m for e in xs if e.action == "reply"
                      for m in re.findall(r"\$\d+\.\d\d", e.params.get("body", "")))
    lists = (p.effects, p.after_approval, p.on_reject, p.fallback)
    return (p.outcome, p.status, *[effs(x) for x in lists], *[monies(x) for x in lists],
            None if p.status == "with_person" else tuple(sorted(set(p.clauses))))


def test_pack_validates():
    issues = new.PACK.issues()
    assert [i for i in issues if not i.startswith("warn:")] == []


def test_engine_matches_legacy_on_grid():
    new_orders, old_orders = _orders(new), _orders(old)
    mismatches = []
    n = 0
    for text in TEXTS:
        facts = extract(text)
        for (no, oo), returns, pol in itertools.product(
                list(zip(new_orders, old_orders)) + [(None, None)], (0, 4, None), (V1, V2)):
            if returns is None and no is not None and no.delivered_on.day % 2:
                continue  # keep the grid fast: unknown return counts on half the orders
            n += 1
            pn = new.decide(facts, new.Ticket("T1", text, None, "HT-1"), no, pol, NOW, returns)
            po = old.decide(facts, old.Ticket("T1", text, None, "HT-1"), oo, pol, NOW, returns)
            if _norm(pn) != _norm(po):
                mismatches.append((text, no and (no.lines[0].paid, (NOW.date() - no.delivered_on).days),
                                   returns, pol.version, pn.rule_id, _norm(po), _norm(pn)))
    assert n > 2000
    assert mismatches == [], f"{len(mismatches)} of {n} differ; first: {mismatches[:3]}"


def test_plan_carries_rule_and_roles():
    p = new.decide(extract("Unused tent, refund."), new.Ticket("T1", "Unused tent, refund.", None,
                                                              "HT-1"),
                   _orders(new)[1], V1, NOW, 0)
    assert p.rule_id == "R1-refund"
    roles = {e.action: e.role for e in p.effects}
    assert roles["refund"] == "money.refund" and roles["reply"] == "message.reply"
