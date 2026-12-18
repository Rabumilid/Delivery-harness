"""Halden Trail decision, run by the kernel's rule engine over the Halden domain pack
(packs/halden-trail: mold.yaml rules R1-R12, pack/calcs.py, pack/templates.yaml).

decide(facts, ticket, order, policy, now, returns_90d) -> Plan, same signature as before.
app/decide_legacy.py keeps the hand-written version as a parity oracle for tests.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from typing import Any

from harness import config
from harness.kernel.pack import load_pack
from harness.kernel.plan import Effect, Plan, money  # noqa: F401  (re-exported for app/execute)

from app.extract import Facts
from app.policy import Policy

PACK_DIR = config.ROOT / "packs" / "halden-trail"
PACK = load_pack(PACK_DIR)
SIGN_OFF = PACK.mold.replies.sign_off
kit_part_amount = PACK.calcs_module.kit_part_amount  # type: ignore[union-attr]


# ------------------------------------------------------------------ inputs (world data)

@dataclass
class KitPart:
    part_id: str
    name: str
    list_price: int


@dataclass
class Line:
    line_id: str
    name: str
    paid: int                       # cents paid for the line
    list_price: int = 0
    final_sale: bool = False
    refunded: int = 0
    remaining: int | None = None    # world's remaining; else paid - refunded
    kit_parts: list[KitPart] = field(default_factory=list)
    sku: str = ""

    @property
    def left(self) -> int:  # R6 cap
        return self.remaining if self.remaining is not None else max(0, self.paid - self.refunded)


@dataclass
class Order:
    order_id: str
    lines: list[Line]
    delivered_on: date | None
    customer_id: str = ""
    email: str = ""
    gift: bool = False
    dispute_open: bool = False
    shipping_fee: int = 0
    shipping_line_id: str | None = None


@dataclass
class Ticket:
    ticket_id: str
    text: str
    customer_email: str | None = None
    order_id: str | None = None


# ------------------------------------------------------------------ adapter

def order_to_snapshot(o: Order) -> dict[str, Any]:
    d = asdict(o)
    d["delivered_on"] = o.delivered_on.isoformat() if o.delivered_on else None
    return d


def policy_params(p: Policy) -> dict[str, Any]:
    out = {f.name: getattr(p, f.name) for f in fields(p) if f.name not in ("version",
                                                                        "effective_from")}
    if out.get("holiday_window"):
        out["holiday_window"] = list(out["holiday_window"])
    return out


def handoff(reason: str, clauses: list[str] | None = None, version: str = "v1") -> Plan:
    """Safe hand-off used by the executor (failures, missing tickets): note + with_person."""
    return PACK.engine.handoff_plan(None, reason, clauses or [], version)  # type: ignore[union-attr]


def decide(facts: Facts, ticket: Ticket, order: Order | None, policy: Policy, now: datetime,
           returns_90d: int | None, order_lookup_failed: bool = False) -> Plan:
    od = order_to_snapshot(order) if order else None
    fd = asdict(facts)
    fd.update(PACK.facts.match_items(ticket.text, od))  # type: ignore[union-attr]
    snapshot = {"order": od, "returns_90d": returns_90d}
    return PACK.engine.decide("ticket.created", fd, snapshot, policy_params(policy), now,  # type: ignore[union-attr]
                              policy.version)
