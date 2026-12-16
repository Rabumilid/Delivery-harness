"""Thin adapter to the Halden Trail world tools.

Argument names come from the world's own tools/list (schema), matched from our semantic names
through a synonym table; a required argument we cannot fill raises (-> hand off, no money).
Responses are normalised defensively; money must be integer cents (the guide), anything else
raises. The first responses per tool are saved to notes/world_samples/ for review.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.decide import KitPart, Line, Order
from harness import config, samples
from harness.world import WorldClient, WorldError

ET = ZoneInfo("America/New_York")

SYN: dict[str, list[str]] = {
    "ticket_id": ["ticket_id", "ticket"],
    "order_id": ["order_id", "order"],
    "line_id": ["line_id", "line", "line_item_id", "item_id"],
    "amount": ["amount", "amount_cents", "cents"],
    "body": ["body", "text", "message", "reply", "content", "note"],
    "status": ["status", "state"],
    "customer": ["customer", "customer_id", "email", "customer_email", "query"],
    "days": ["days", "window_days", "period_days"],
    "channel": ["channel", "channel_name"],
    "subject": ["subject", "title", "summary", "description"],
    "approval_id": ["approval_id"],
    "idempotency_key": ["idempotency_key", "idem_key"],
    "reason": ["reason", "memo", "note"],
    "free": ["free", "prepaid", "waive_fee", "free_label"],
}


# Real worlds name some tools differently from the brief (seen in the contract-check world:
# payments_get, payments_issue_credit). First name offered by the token wins.
TOOL_ALIASES: dict[str, list[str]] = {
    "payments_get_order": ["payments_get_order", "payments_get", "payments_order_get"],
    "payments_find_orders": ["payments_find_orders", "payments_find", "payments_search"],
    "payments_credit": ["payments_credit", "payments_issue_credit", "payments_store_credit"],
    "payments_exchange": ["payments_exchange", "payments_issue_exchange"],
    "payments_replacement": ["payments_replacement", "payments_issue_replacement"],
    "payments_label": ["payments_label", "payments_return_label", "payments_issue_label"],
    "helpdesk_note": ["helpdesk_note", "helpdesk_add_note", "helpdesk_internal_note"],
    "helpdesk_customer_returns": ["helpdesk_customer_returns", "helpdesk_returns"],
}
# Our semantic value -> acceptable values, tried in order against the schema's enum.
ENUM_ALIASES: dict[str, list[str]] = {
    "with_person": ["with_person", "escalated", "open"],
    "waiting_on_customer": ["waiting_on_customer", "pending", "waiting"],
    "solved": ["solved", "closed"],
}


class Unfillable(WorldError):
    pass


def resolve(w: WorldClient, tool: str) -> str | None:
    for name in TOOL_ALIASES.get(tool, [tool]):
        if name in w.tools:
            return name
    return None


def _fit_enum(prop: str, value: Any, schema: dict[str, Any]) -> Any:
    enum = ((schema.get("properties") or {}).get(prop) or {}).get("enum")
    if not enum or value in enum:
        return value
    for v in ENUM_ALIASES.get(str(value), []):
        if v in enum:
            return v
    raise Unfillable(prop, f"value {value!r} not in {enum}", retryable=False)


async def call(w: WorldClient, tool: str, deadline_s: float = 30.0, **sem: Any) -> Any:
    if not w.tools:
        await w.list_tools()
    real = resolve(w, tool)
    if real is None:
        raise Unfillable(tool, "tool not offered by this token", retryable=False)
    tool = real
    required, props = await w.arg_names(tool)
    schema = (w.tools.get(tool) or {}).get("inputSchema") or {}
    args: dict[str, Any] = {}
    for prop in props:
        if prop in sem and sem[prop] is not None:
            args[prop] = _fit_enum(prop, sem[prop], schema)
            continue
        for key, syns in SYN.items():
            if prop in syns and sem.get(key) is not None:
                args[prop] = _fit_enum(prop, sem[key], schema)
                break
    missing = [r for r in required if r not in args]
    if missing:
        raise Unfillable(tool, f"cannot fill required arguments {missing}", retryable=False)
    res = await w.call(tool, args, deadline_s=deadline_s)
    # Halden answers lookups of unknown ids as success wrapping {"error": "order_unknown"}
    if isinstance(res, dict) and res.get("error") and len(res) <= 2:
        msg = f"{tool}: {res.get('error')}"
        raise WorldError(tool, msg, retryable=bool(re.search(r"503|unavailable", msg, re.I)))
    try:
        samples.save_raw(f"world.{tool}", {"args": args, "result": res})
    except Exception:
        pass
    return res


# ------------------------------------------------------------------ normalisers

def _get(d: Any, *keys: str) -> Any:
    if not isinstance(d, dict):
        return None
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def cents(v: Any, field: str) -> int:
    if isinstance(v, bool) or v is None:
        raise ValueError(f"{field}: missing money value")
    if isinstance(v, int):
        return v
    if isinstance(v, dict):  # {"amount": 1234, "currency": "usd"}
        return cents(_get(v, "amount", "cents", "value"), field)
    if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()):
        return int(v)
    raise ValueError(f"{field}: not integer cents ({v!r})")


def to_date(v: Any) -> date | None:
    if not v:
        return None
    s = str(v)
    try:
        if len(s) == 10:
            return date.fromisoformat(s)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (dt.astimezone(ET) if dt.tzinfo else dt.replace(tzinfo=ET)).date()
    except ValueError:
        return None


def to_dt(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=ET)
    except ValueError:
        return None


def _unwrap(res: Any, *keys: str) -> Any:
    for k in keys:
        if isinstance(res, dict) and isinstance(res.get(k), dict):
            return res[k]
    return res


def parse_order(res: Any) -> Order:
    o = _unwrap(res, "order")
    if not isinstance(o, dict):
        raise ValueError("order: not an object")
    raw_lines = _get(o, "lines", "items", "line_items") or []
    if isinstance(raw_lines, dict):  # Halden: {"L1": {...}, "L2": {...}}
        raw_lines = [dict(v, line_id=v.get("line_id") or k) if isinstance(v, dict) else v
                     for k, v in raw_lines.items()]
    lines: list[Line] = []
    shipping_fee, shipping_line = cents(_get(o, "shipping_fee", "shipping") or 0, "shipping_fee"), None
    for r in raw_lines:
        lid = str(_get(r, "line_id", "id") or "")
        kind = str(_get(r, "type", "kind") or "").lower()
        if kind == "shipping" or str(_get(r, "sku") or "").lower() == "shipping" or lid.upper() == "SHIP":
            shipping_line, shipping_fee = lid, cents(_get(r, "paid", "amount"), "shipping paid")
            continue
        parts = [KitPart(str(_get(p, "part_id", "sku", "id", "name") or ""),
                         str(_get(p, "name", "title", "product") or ""),
                         cents(_get(p, "list_price", "price"), "kit part list_price"))
                 for p in (_get(r, "kit_parts", "parts", "kit", "components") or [])
                 if isinstance(p, dict)]
        rem = _get(r, "remaining", "refundable")
        lines.append(Line(
            line_id=lid, name=str(_get(r, "name", "title", "product", "description") or ""),
            paid=cents(_get(r, "paid", "amount_paid", "price_paid", "paid_cents"), "line paid"),
            list_price=cents(_get(r, "list_price") or 0, "line list_price"),
            final_sale=bool(_get(r, "final_sale") or False),
            refunded=cents(_get(r, "refunded") or 0, "line refunded") +
            cents(_get(r, "credited") or 0, "line credited"),
            remaining=cents(rem, "line remaining") if rem is not None else None,
            kit_parts=parts, sku=str(_get(r, "sku") or "")))
    if not lines or any(not ln.line_id for ln in lines):
        raise ValueError("order: no usable lines")
    delivered = to_date(_get(o, "delivered_at", "delivered_on", "delivery_date", "delivered"))
    if delivered is None:  # some orders keep the date per line
        ds = {to_date(_get(r, "delivered_at", "delivered_on", "delivery_date")) for r in raw_lines}
        ds.discard(None)
        delivered = ds.pop() if len(ds) == 1 else None
    cust = _get(o, "customer")
    return Order(order_id=str(_get(o, "order_id", "id") or ""), lines=lines, delivered_on=delivered,
                 customer_id=str(_get(o, "customer_id") or _get(cust, "id", "customer_id") or
                                 (cust if isinstance(cust, str) else "") or ""),
                 email=str(_get(o, "email", "customer_email") or _get(cust, "email") or "").lower(),
                 gift=bool(_get(o, "gift", "is_gift") or False),
                 dispute_open=bool(_get(o, "dispute_open", "dispute") or False),
                 shipping_fee=shipping_fee, shipping_line_id=shipping_line)


def parse_ticket(res: Any) -> dict[str, Any]:
    """helpdesk_get_ticket -> {ticket_id, ticket, text, replies, merged_into}; read TOP-LEVEL text."""
    if not isinstance(res, dict):
        raise ValueError("ticket: not an object")
    t = res.get("ticket") if isinstance(res.get("ticket"), dict) else {}
    text = res.get("text") if isinstance(res.get("text"), str) and res.get("text") else \
        (t.get("text") or t.get("body") or "")
    cust = t.get("customer")
    return {
        "ticket_id": str(res.get("ticket_id") or t.get("ticket_id") or t.get("id") or ""),
        "text": str(text),
        "email": str(t.get("email") or t.get("customer_email") or
                     (cust.get("email") if isinstance(cust, dict) else "") or "").lower() or None,
        "customer_id": str(t.get("customer_id") or (cust.get("id") if isinstance(cust, dict) else
                                                     cust if isinstance(cust, str) else "") or "") or None,
        "created_at": to_dt(t.get("created_at") or t.get("created") or res.get("created_at")),
        "order_id": str(t.get("order_id") or "") or None,
        "merged_into": res.get("merged_into"),
        "status": t.get("status"),
    }


def parse_order_list(res: Any) -> list[dict[str, Any]]:
    items = res if isinstance(res, list) else _get(res, "orders", "results", "items", "order_ids") or []
    return [i if isinstance(i, dict) else {"order_id": str(i)} for i in items
            if isinstance(i, dict) or (isinstance(i, str) and i)]


def parse_count(res: Any) -> int:
    if isinstance(res, int):
        return res
    if isinstance(res, list):
        return len(res)
    v = _get(res, "count", "returns_count", "total", "returns")
    if isinstance(v, list):
        return len(v)
    if isinstance(v, int):
        return v
    raise ValueError(f"returns count: unexpected {json.dumps(res)[:200]}")


def approval_id_of(res: Any) -> str:
    v = _get(res, "approval_id", "id") or _get(_get(res, "approval") or {}, "approval_id", "id")
    if not v:
        raise ValueError("teamchat_request_approval returned no approval id")
    return str(v)


_clients: dict[tuple[str, str], WorldClient] = {}


async def client(mcp_url: str, token: str) -> WorldClient:
    """One warm client per (world, token) in this app process (connecting costs seconds)."""
    key = (mcp_url, token)
    if key not in _clients:
        _clients[key] = WorldClient(mcp_url, token, label="app")
    return _clients[key]


def world_for(product_id: str) -> tuple[str, str] | None:
    from harness import store
    for o in store.orders_for_product(product_id):
        w = o.get("world") or {}
        if o["kind"] != "change" and config.world_url_ok(w.get("mcp_url")) and w.get("app_token"):
            return w["mcp_url"], w["app_token"]
    return None
