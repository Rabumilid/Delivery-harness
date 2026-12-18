"""Halden Trail calcs: amounts in integer cents (Decimal, ROUND_HALF_UP). Pure; read only the
CalcView (facts, snapshot paths, params, vars). Never see customer text."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from harness.kernel.calcs import CalcRegistry

calcs = CalcRegistry()


def pct_of(cents: int, pct: int) -> int:
    return int((Decimal(cents) * Decimal(pct) / Decimal(100)).quantize(Decimal(1), ROUND_HALF_UP))


def kit_part_amount(kit_paid: int, part_list: int, kit_lists: list[int]) -> int:
    """R12: kit price x part list price / sum of kit list prices, rounded half up to the cent."""
    total = sum(kit_lists)
    if total <= 0:
        raise ValueError("kit list prices sum to zero")
    return int((Decimal(kit_paid) * Decimal(part_list) / Decimal(total)).quantize(Decimal(1),
                                                                               ROUND_HALF_UP))


def left(ln: dict) -> int:
    """R6 cap: what is still refundable on the line."""
    rem = ln.get("remaining")
    return int(rem) if rem is not None else max(0, int(ln["paid"]) - int(ln.get("refunded") or 0))


def returned_lines(c) -> list[dict]:
    ids = c.fact("lines") or []
    lines = c.path("order.lines") or []
    return [ln for ln in lines if ln["line_id"] in ids]


def line_base(c, ln: dict) -> tuple[int, list[str]]:
    part_id = (c.fact("parts") or {}).get(ln["line_id"])
    if part_id:
        parts = ln.get("kit_parts") or []
        part = next(p for p in parts if p["part_id"] == part_id)
        amt = kit_part_amount(int(ln["paid"]), int(part["list_price"]),
                              [int(p["list_price"]) for p in parts])
        return min(amt, left(ln)), ["R12", "R6"]
    return left(ln), ["R6"]


@calcs.register("has_kit")
def has_kit(c) -> bool:
    return any(ln.get("kit_parts") for ln in c.path("order.lines") or [])


@calcs.register("ask_what")
def ask_what(c) -> str:
    kits = [ln for ln in c.path("order.lines") or [] if ln.get("kit_parts")]
    if kits:
        k = kits[0]
        return (f"which part of the {k['name']} you are returning "
                f"({', '.join(p['name'] for p in k['kit_parts'])}), or whether it is the whole kit")
    return "which item from your order you are returning"


@calcs.register("final_sale")
def final_sale(c) -> dict:
    hits = [ln["name"] for ln in returned_lines(c) if ln.get("final_sale")]
    return {"hit": bool(hits), "names": ", ".join(hits)}


@calcs.register("refund_days")
def refund_days(c) -> int:
    """R1 window; the holiday window (change order) applies by delivery date."""
    window, hdays = c.param("holiday_window"), c.param("holiday_full_refund_days")
    delivered = c.path("order.delivered_on")
    if window and hdays and delivered:
        md = str(delivered)[5:10]
        if str(window[0]) <= md <= str(window[1]):
            return int(hdays)
    return int(c.param("full_refund_days"))


@calcs.register("error_line")
def error_line(c) -> dict:
    ln = returned_lines(c)[0]
    return {"line": ln["line_id"], "name": ln["name"]}


@calcs.register("error_refund")
def error_refund(c) -> dict:
    """R3/R5: full refund of the one faulty line (kit part if named, capped by R6) plus the
    original shipping fee as its own line."""
    ln = returned_lines(c)[0]
    base, cap = line_base(c, ln)
    items = [{"line": ln["line_id"], "amount": base, "name": ln["name"]}]
    fee, ship_line = c.path("order.shipping_fee") or 0, c.path("order.shipping_line_id")
    if fee > 0 and ship_line:
        items.append({"line": ship_line, "amount": int(fee), "name": "shipping",
                      "params": {"shipping": True}})
    what = {"defective": "faulty", "damaged_on_arrival": "damaged on arrival",
            "wrong_item": "not the item you ordered"}.get(c.fact("condition"), "faulty")
    return {"lines": items, "cite": cap, "first_line": ln["line_id"], "item": ln["name"],
            "base": base, "what": what,
            "ship_text": " plus the original shipping fee" if len(items) > 1 else ""}


@calcs.register("unused_amounts")
def unused_amounts(c) -> dict:
    """R1/R2/R8 amounts per returned line: R12 kit part, R6 cap, R7 missing parts (before the
    fee), R5 label fee once per return, late-credit bonus on late credits (change order)."""
    late, gift = bool(c.var("late")), bool(c.var("gift"))
    credit = late or gift
    fee_left = int(c.param("label_fee_cents"))
    bonus = int(c.param("late_credit_bonus_pct") or 0)
    cites = ["R5"]
    items = []
    incomplete = c.fact("condition") == "incomplete"
    for ln in returned_lines(c):
        base, extra = line_base(c, ln)
        cites += extra
        if incomplete or (c.fact("missing_parts") and ln["line_id"] not in (c.fact("parts") or {})):
            base -= pct_of(base, int(c.param("missing_parts_pct")))
            cites.append("R7")
        fee = min(fee_left, base)
        base -= fee
        fee_left -= fee
        if credit and late and bonus:
            base += pct_of(base, bonus)
        items.append({"line": ln["line_id"], "amount": base, "name": ln["name"]})
    return {"lines": items, "cite": cites, "total": sum(i["amount"] for i in items),
            "names": ", ".join(i["name"] for i in items),
            "first_line": items[0]["line"] if items else "-",
            "nonpositive": any(i["amount"] <= 0 for i in items)}
