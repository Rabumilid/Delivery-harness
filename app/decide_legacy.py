"""LEGACY (frozen copy of app/decide.py before the rule engine): parity oracle for tests only.

Same inputs -> same Plan. All money in integer cents, computed with Decimal and ROUND_HALF_UP at
the end of each line's computation. Uncertain -> hand to a person, no money moves.
"""
from __future__ import annotations

import re

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.extract import Facts
from app.policy import Policy

SIGN_OFF = "Halden Trail Support"


# ------------------------------------------------------------------ inputs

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


# ------------------------------------------------------------------ outputs

@dataclass
class Effect:
    action: str            # request_approval|refund|credit|exchange|replacement|label|reply|note|set_status
    line_id: str = "-"
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Plan:
    outcome: str                       # handled | deferred
    status: str                        # solved | waiting_on_customer | with_person
    effects: list[Effect]
    clauses: list[str]
    summary: str
    after_approval: list[Effect] = field(default_factory=list)
    on_reject: list[Effect] = field(default_factory=list)
    fallback: list[Effect] = field(default_factory=list)  # if replacement is out of stock
    policy_version: str = "v1"

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Plan":
        conv = lambda xs: [Effect(**e) for e in xs]  # noqa: E731
        return Plan(**{**d, "effects": conv(d["effects"]), "after_approval": conv(d["after_approval"]),
                       "on_reject": conv(d["on_reject"]), "fallback": conv(d["fallback"])})


# ------------------------------------------------------------------ money

def money(cents: int) -> str:
    return f"${Decimal(cents) / 100:.2f}"


def pct_of(cents: int, pct: int) -> int:
    return int((Decimal(cents) * Decimal(pct) / Decimal(100)).quantize(Decimal(1), ROUND_HALF_UP))


def kit_part_amount(kit_paid: int, part_list: int, kit_lists: list[int]) -> int:
    """R12: kit price x part list price / sum of kit list prices, rounded half up to the cent."""
    total = sum(kit_lists)
    if total <= 0:
        raise ValueError("kit list prices sum to zero")
    return int((Decimal(kit_paid) * Decimal(part_list) / Decimal(total)).quantize(Decimal(1),
                                                                               ROUND_HALF_UP))


# ------------------------------------------------------------------ helpers

def _reply(body: str) -> Effect:
    return Effect("reply", params={"body": f"{body}\n\n{SIGN_OFF}"})


def handoff(reason: str, clauses: list[str] | None = None, version: str = "v1") -> Plan:
    note = f"Handed to a person: {reason}. No refund decision was made; no money moved."
    return Plan("handled", "with_person",
                [Effect("note", params={"body": note}), Effect("set_status", params={"status": "with_person"})],
                clauses or [], f"with_person: {reason}", policy_version=version)


def _words(s: str) -> set[str]:
    return {w for w in "".join(c.lower() if c.isalnum() else " " for c in s).split() if len(w) >= 4}


def _words3(s: str) -> set[str]:
    return {w for w in "".join(c.lower() if c.isalnum() else " " for c in s).split() if len(w) >= 3}


KEEP = ("keep", "keeping", "kept", "only the", "just the")


def match_lines(order: Order, text: str) -> tuple[list[Line], dict[str, KitPart]]:
    """Lines the customer is returning, plus kit parts named alone. Empty = cannot tell.
    Kit lines: exactly one part named (short names like 'pan' count) -> that part only (R12).
    Several parts named while keeping something -> cannot tell (hand off)."""
    tw, tw3 = _words(text), _words3(text)
    low = text.lower()
    keeping = any(k in low for k in KEEP)
    hits: list[Line] = []
    parts: dict[str, KitPart] = {}
    for ln in order.lines:
        name_hit = bool(_words(ln.name) & tw) or (ln.sku and ln.sku.lower() in low)
        part_hits = [p for p in ln.kit_parts if _words3(p.name) & tw3]
        kept_words = set()
        for m in re.finditer(r"\b(?:keep|keeping|kept|hold(?:ing)? on to)\b([^.;!?]{0,40})", low):
            kept_words |= _words3(m.group(1))
        kept = [p for p in part_hits if _words3(p.name) & kept_words]
        if kept and len(part_hits) > len(kept):
            part_hits = [p for p in part_hits if p not in kept]
        if ln.kit_parts and len(part_hits) == 1 and (keeping or len(ln.kit_parts) > 1):
            hits.append(ln)
            parts[ln.line_id] = part_hits[0]
        elif ln.kit_parts and keeping and (name_hit or part_hits):
            return [], {}  # partial kit return we cannot map to one part
        elif name_hit or part_hits:
            hits.append(ln)
    if not hits and len(order.lines) == 1 and not (order.lines[0].kit_parts and keeping):
        hits = list(order.lines)
    return hits, parts


# ------------------------------------------------------------------ decide

def decide(facts: Facts, ticket: Ticket, order: Order | None, policy: Policy, now: datetime,
           returns_90d: int | None, order_lookup_failed: bool = False) -> Plan:
    v = policy.version
    # R11 first: never decide these
    if facts.injury_or_safety:
        return handoff("injury or safety incident reported (R11)", ["R11"], v)
    if facts.legal_threat:
        return handoff("legal threat (R11)", ["R11"], v)
    if getattr(facts, "dispute", False):
        return handoff("customer reports a payment dispute or chargeback (R11)", ["R11"], v)
    # R9: need an order number or an email matching the order
    if order is None:
        body = ("Thanks for getting in touch. To look into your return we need your order number "
                "or the email address used on the order (policy R9). Please reply with either one.")
        return Plan("handled", "waiting_on_customer",
                    [_reply(body), Effect("set_status", params={"status": "waiting_on_customer"})],
                    ["R9"], "asked the customer for an order number or email (R9)", policy_version=v)
    if order.dispute_open:
        return handoff("open payment dispute on the order (R11)", ["R11"], v)
    if returns_90d is None:
        return handoff("could not check the customer's recent returns (R11)", ["R11"], v)
    if returns_90d > policy.max_returns_90d:
        return handoff(f"{returns_90d} returns in the last 90 days, more than "
                       f"{policy.max_returns_90d} (R11)", ["R11"], v)
    if facts.condition == "unknown":
        return handoff("could not tell the item's condition from the message", [], v)
    lines, parts = match_lines(order, ticket.text)
    if not lines:  # ask, take no other action (kit part unclear, several items, none named)
        kits = [ln for ln in order.lines if ln.kit_parts]
        what = (f"which part of the {kits[0].name} you are returning "
                f"({', '.join(p.name for p in kits[0].kit_parts)}), or whether it is the whole kit"
                if kits else "which item from your order you are returning")
        return Plan("handled", "waiting_on_customer",
                    [_reply(f"Thanks for your message. Please tell us {what}, and we will "
                            "process the return right away."),
                     Effect("set_status", params={"status": "waiting_on_customer"})],
                    ["R12"] if kits else [], "asked which item/part is being returned",
                    policy_version=v)
    if order.delivered_on is None:
        return handoff("order has no delivery date", [], v)
    day = (now.date() - order.delivered_on).days
    if day < 0:
        return handoff("delivery date is after the ticket date", [], v)

    halden_error = facts.condition in ("defective", "damaged_on_arrival", "wrong_item")
    if halden_error:
        return _halden_error(facts, order, lines, parts, policy, day)
    if any(ln.final_sale for ln in lines):
        names = ", ".join(ln.name for ln in lines if ln.final_sale)
        body = (f"Thanks for your message. {names} was sold as final sale, so it cannot be returned "
                f"unless it is defective (policy R4).")
        return Plan("handled", "solved", [_reply(body), Effect("set_status", params={"status": "solved"})],
                    ["R4"], f"declined: final sale (R4), day {day}", policy_version=v)
    if facts.condition == "used":
        body = ("Thanks for your message. Returns are accepted for unused items in their original "
                "condition (policy R1, R2), so we cannot accept this one.")
        return Plan("handled", "solved", [_reply(body), Effect("set_status", params={"status": "solved"})],
                    ["R1", "R2"], f"declined: item used (R1/R2), day {day}", policy_version=v)
    return _unused(facts, order, lines, parts, policy, day)


def _line_base(ln: Line, parts: dict[str, KitPart]) -> tuple[int, list[str]]:
    if ln.line_id in parts:
        p = parts[ln.line_id]
        amt = kit_part_amount(ln.paid, p.list_price, [x.list_price for x in ln.kit_parts])
        return min(amt, ln.left), ["R12", "R6"]
    return ln.left, ["R6"]


def _halden_error(facts: Facts, order: Order, lines: list[Line], parts: dict[str, KitPart],
                  policy: Policy, day: int) -> Plan:
    v = policy.version
    clauses = ["R5"]
    if facts.condition == "defective":
        clauses.insert(0, "R3")
        if day > policy.defect_days:
            body = ("Thanks for your message. Defects are covered for one year from delivery "
                    "(policy R3); this item was delivered more than a year ago, so we cannot accept it.")
            return Plan("handled", "solved", [_reply(body), Effect("set_status", params={"status": "solved"})],
                        ["R3"], f"declined: defect after {policy.defect_days} days (R3)", policy_version=v)
    if len(lines) != 1:
        return handoff("more than one item reported faulty in one ticket", clauses, v)
    ln = lines[0]
    base, cap_clauses = _line_base(ln, parts)
    refund_effects = [Effect("refund", ln.line_id, {"amount": base}),
                      Effect("label", ln.line_id, {"free": True})]
    shipping = []
    if order.shipping_fee > 0 and order.shipping_line_id:
        shipping = [Effect("refund", order.shipping_line_id, {"amount": order.shipping_fee,
                                                              "shipping": True})]
    want_refund = facts.condition != "defective" or facts.declines_replacement
    if facts.condition == "defective" and not want_refund:
        body = (f"Sorry that your {ln.name} is faulty. We are sending a replacement and a free return "
                f"label for the faulty one (policy R3, R5).")
        fb_body = (f"Sorry that your {ln.name} is faulty. A replacement is not available, so we are "
                   f"refunding {money(base)} in full and sending a free return label (policy R3, R5).")
        fallback = _with_approval(refund_effects + shipping, fb_body, base, ln, policy, clauses)
        return Plan("handled", "solved",
                    [Effect("replacement", ln.line_id, {}), Effect("label", ln.line_id, {"free": True}),
                     _reply(body), Effect("set_status", params={"status": "solved"})],
                    clauses, f"replacement + free label for {ln.name} (R3, R5)", fallback=fallback,
                    policy_version=v)
    what = {"defective": "faulty", "damaged_on_arrival": "damaged on arrival",
            "wrong_item": "not the item you ordered"}[facts.condition]
    body = (f"Sorry that your {ln.name} was {what}. We are refunding {money(base)} in full"
            f"{' plus the original shipping fee' if shipping else ''} and sending a free return label "
            f"(policy {', '.join(clauses)}).")
    effects = _with_approval(refund_effects + shipping, body, base, ln, policy, clauses + cap_clauses)
    if effects and effects[0].action == "request_approval":
        return _approval_plan(effects, ln, base, policy, clauses + cap_clauses + ["R10"])
    return Plan("handled", "solved", effects, clauses + cap_clauses,
                f"refund {money(base)} for {ln.name} ({facts.condition}; R5)", policy_version=v)


def _with_approval(money_effects: list[Effect], body: str, amount: int, ln: Line, policy: Policy,
                   clauses: list[str]) -> list[Effect]:
    done = money_effects + [_reply(body), Effect("set_status", params={"status": "solved"})]
    if amount > policy.approval_limit_cents:  # R10: strictly above
        return [Effect("request_approval", ln.line_id, {"amount": amount,
                                                        "subject": f"{ln.name}: {money(amount)}"}),
                *done]
    return done


def _approval_plan(effects: list[Effect], ln: Line, amount: int, policy: Policy,
                   clauses: list[str]) -> Plan:
    req, after = effects[0], effects[1:]
    hold = _reply("Thanks for your patience. Your return qualifies and the amount needs a quick "
                  "approval from our finance team (policy R10). We will confirm as soon as it is approved.")
    on_reject = [Effect("note", params={"body": f"Approval for {money(amount)} on {ln.name} was rejected; "
                                                "needs a person. No money moved."}),
                 _reply("Thanks for your patience. Our team needs to review your return personally "
                        "and will get back to you shortly."),
                 Effect("set_status", params={"status": "with_person"})]
    return Plan("deferred", "waiting", [req, hold], sorted(set(clauses)),
                f"approval requested for {money(amount)} on {ln.name} (R10, limit "
                f"{money(policy.approval_limit_cents)})", after_approval=after, on_reject=on_reject,
                policy_version=policy.version)


def _unused(facts: Facts, order: Order, lines: list[Line], parts: dict[str, KitPart],
            policy: Policy, day: int) -> Plan:
    v = policy.version
    refund_days = policy.refund_days_for(order.delivered_on)  # type: ignore[arg-type]
    gift = facts.is_gift_recipient or order.gift
    if day > policy.credit_days:
        body = (f"Thanks for your message. Returns are accepted up to {policy.credit_days} days after "
                f"delivery (policy R2); this order was delivered {day} days ago, so we cannot accept it.")
        return Plan("handled", "solved", [_reply(body), Effect("set_status", params={"status": "solved"})],
                    ["R2"], f"declined: day {day} > {policy.credit_days} (R2)", policy_version=v)
    late = day > refund_days
    mode = "credit" if (gift or late) else "refund"
    clauses = ["R1"] if mode == "refund" else (["R8"] if gift and not late else ["R2"] + (["R8"] if gift else []))
    clauses.append("R5")
    amounts: list[tuple[Line, int]] = []
    fee_left = policy.label_fee_cents
    for ln in lines:
        base, extra = _line_base(ln, parts)
        clauses += extra
        if facts.condition == "incomplete" or (facts.missing_parts and ln.line_id not in parts):
            base -= pct_of(base, policy.missing_parts_pct)
            clauses.append("R7")
        fee = min(fee_left, base)
        base -= fee
        fee_left -= fee
        if mode == "credit" and late and policy.late_credit_bonus_pct:
            base += pct_of(base, policy.late_credit_bonus_pct)
        amounts.append((ln, base))
    clauses = sorted(set(clauses), key=lambda c: int(c[1:]))
    if any(a <= 0 for _, a in amounts):
        return handoff("computed amount is zero or negative", clauses, v)
    total = sum(a for _, a in amounts)
    names = ", ".join(ln.name for ln, _ in amounts)
    if mode == "credit" and late and not gift and facts.intent not in ("credit", "exchange"):
        body = (f"Thanks for your message. Your return is {day} days after delivery, so a refund is no "
                f"longer possible, but you can choose store credit of {money(total)} or an exchange "
                f"(policy {', '.join(clauses)}). Please reply with your choice.")
        return Plan("handled", "waiting_on_customer",
                    [_reply(body), Effect("set_status", params={"status": "waiting_on_customer"})],
                    clauses, f"offered credit {money(total)} or exchange for {names}, waiting on "
                             f"customer (day {day})", policy_version=v)
    if mode == "credit" and facts.intent == "exchange" and not gift:
        effects = [Effect("exchange", ln.line_id, {}) for ln, _ in amounts]
        effects += [Effect("label", amounts[0][0].line_id, {"free": False}),
                    _reply(f"Thanks. We are arranging an exchange for {names} (policy "
                           f"{', '.join(clauses)}). A return label is on its way."),
                    Effect("set_status", params={"status": "solved"})]
        return Plan("handled", "solved", effects, clauses, f"exchange for {names} (day {day})",
                    policy_version=v)
    action = mode
    money_effects = [Effect(action, ln.line_id, {"amount": a}) for ln, a in amounts]
    money_effects.append(Effect("label", amounts[0][0].line_id, {"free": False}))
    what = "refund to your original payment method" if mode == "refund" else "store credit"
    body = (f"Thanks for your message. We are issuing {money(total)} as {what} for {names} "
            f"(policy {', '.join(clauses)}; the {money(policy.label_fee_cents)} return label fee is "
            f"deducted once). A return label is on its way.")
    over = [(ln, a) for ln, a in amounts if a > policy.approval_limit_cents]
    if len(over) > 1:
        return handoff("more than one line needs approval", clauses, v)
    done = money_effects + [_reply(body), Effect("set_status", params={"status": "solved"})]
    if over:
        ln, a = over[0]
        req = Effect("request_approval", ln.line_id, {"amount": a, "subject": f"{ln.name}: {money(a)}"})
        return _approval_plan([req, *done], ln, a, policy, clauses + ["R10"])
    return Plan("handled", "solved", done, clauses,
                f"{action} {money(total)} for {names} (day {day}; {', '.join(clauses)})", policy_version=v)
