"""In-memory fake of the Halden Trail services (guide tool names; amounts in cents).

Argument names here are our best reading of the guide; the app maps onto whatever schema the
real world publishes. Idempotency keys are honoured: same key -> same result, no new effect.
Seed/inspect with the admin routes in fake_world.server.
"""
from __future__ import annotations

import itertools
import json
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

H: dict[str, Any] = {"tickets": {}, "orders": {}, "returns": {}, "out_of_stock": set(),
                     "effects": [], "by_key": {}, "approvals": {}, "fail": {}, "statuses": {},
                     "replies": [], "notes": []}
_ids = itertools.count(1)


def seed(data: dict[str, Any]) -> None:
    H["tickets"].update(data.get("tickets", {}))
    H["orders"].update(data.get("orders", {}))
    H["returns"].update(data.get("returns", {}))
    H["out_of_stock"].update(data.get("out_of_stock", []))


def state() -> dict[str, Any]:
    return {k: (sorted(v) if isinstance(v, set) else v) for k, v in H.items() if k != "by_key"}


def _err(code: str):
    raise ToolError(json.dumps({"error": {"code": code}}))


def _maybe_fail(tool: str) -> None:
    for prefix, n in list(H["fail"].items()):
        if tool.startswith(prefix) and n > 0:
            H["fail"][prefix] = n - 1
            raise ToolError("503 service unavailable, try again")


def _once(tool: str, key: str, fn) -> Any:
    if key in H["by_key"]:
        return H["by_key"][key]
    res = fn()
    H["by_key"][key] = res
    H["effects"].append({"tool": tool, "key": key, "result": res})
    return res


def _line(order_id: str, line_id: str) -> dict[str, Any]:
    o = H["orders"].get(order_id) or _err("order_not_found")
    for ln in o["lines"]:
        if ln["line_id"] == line_id:
            return ln
    _err("line_not_found")


def register(mcp) -> None:
    @mcp.tool()
    async def helpdesk_get_ticket(ticket_id: str) -> dict[str, Any]:
        """Read a ticket. Customer message is the top-level text."""
        _maybe_fail("helpdesk_get_ticket")
        t = H["tickets"].get(ticket_id) or _err("ticket_not_found")
        return {"ticket_id": ticket_id, "ticket": {**{k: v for k, v in t.items() if k != "text"},
                                                   "text": ""},
                "text": t["text"], "replies": [], "merged_into": t.get("merged_into")}

    @mcp.tool()
    async def helpdesk_reply(ticket_id: str, body: str, idempotency_key: str) -> dict[str, Any]:
        """Reply to the customer."""
        _maybe_fail("helpdesk_reply")
        return _once("helpdesk_reply", idempotency_key,
                     lambda: (H["replies"].append({"ticket_id": ticket_id, "body": body}),
                              {"reply_id": f"r{next(_ids)}"})[1])

    @mcp.tool()
    async def helpdesk_note(ticket_id: str, body: str, idempotency_key: str) -> dict[str, Any]:
        """Internal note."""
        return _once("helpdesk_note", idempotency_key,
                     lambda: (H["notes"].append({"ticket_id": ticket_id, "body": body}),
                              {"note_id": f"n{next(_ids)}"})[1])

    @mcp.tool()
    async def helpdesk_set_status(ticket_id: str, status: str, idempotency_key: str) -> dict[str, Any]:
        """Set status: waiting_on_customer | with_person | solved."""
        if status not in ("waiting_on_customer", "with_person", "solved"):
            _err("bad_status")
        return _once("helpdesk_set_status", idempotency_key,
                     lambda: (H["statuses"].__setitem__(ticket_id, status), {"status": status})[1])

    @mcp.tool()
    async def helpdesk_customer_returns(customer: str, days: int) -> dict[str, Any]:
        """Returns by a customer in the last N days."""
        return {"customer": customer, "days": days, "count": H["returns"].get(customer, 0)}

    @mcp.tool()
    async def payments_get_order(order_id: str) -> dict[str, Any]:
        """Order with lines (cents)."""
        _maybe_fail("payments_get_order")
        o = H["orders"].get(order_id) or _err("order_not_found")
        return {"order": o}

    @mcp.tool()
    async def payments_find_orders(query: str) -> dict[str, Any]:
        """Orders matching a search (real Halden shape: {"order_ids": [...]})."""
        return {"order_ids": [o["order_id"] for o in H["orders"].values()
                              if query and query.lower() in (o.get("email") or "").lower()]}

    @mcp.tool()
    async def payments_refund(order_id: str, line_id: str, amount: int, idempotency_key: str,
                              reason: str = "") -> dict[str, Any]:
        """Refund one line (irreversible). More than its remaining is refused."""
        _maybe_fail("payments_refund")

        def do():
            ln = _line(order_id, line_id)
            if amount > ln["remaining"]:
                _err("amount_exceeds_remaining")
            ln["remaining"] -= amount
            ln["refunded"] += amount
            return {"refund_id": f"rf{next(_ids)}", "order_id": order_id, "line_id": line_id,
                    "amount": amount, "status": "pending"}
        return _once("payments_refund", idempotency_key, do)

    @mcp.tool()
    async def payments_credit(order_id: str, amount: int, idempotency_key: str,
                              line_id: str = "", reason: str = "") -> dict[str, Any]:
        """Issue store credit."""
        return _once("payments_credit", idempotency_key,
                     lambda: {"credit_id": f"c{next(_ids)}", "amount": amount, "line_id": line_id})

    @mcp.tool()
    async def payments_exchange(order_id: str, line_id: str, idempotency_key: str) -> dict[str, Any]:
        """Exchange a line."""
        return _once("payments_exchange", idempotency_key,
                     lambda: {"exchange_id": f"x{next(_ids)}", "line_id": line_id})

    @mcp.tool()
    async def payments_replacement(order_id: str, line_id: str, idempotency_key: str) -> dict[str, Any]:
        """Send a replacement; out_of_stock when none is left."""
        if line_id in H["out_of_stock"]:
            _err("out_of_stock")
        return _once("payments_replacement", idempotency_key,
                     lambda: {"replacement_id": f"rp{next(_ids)}", "line_id": line_id})

    @mcp.tool()
    async def payments_label(order_id: str, line_id: str, free: bool, idempotency_key: str) -> dict[str, Any]:
        """Return label."""
        return _once("payments_label", idempotency_key,
                     lambda: {"label_id": f"lb{next(_ids)}", "free": free})

    @mcp.tool()
    async def teamchat_request_approval(channel: str, subject: str, amount: int,
                                        idempotency_key: str) -> dict[str, Any]:
        """Ask for approval in a channel (no '#')."""
        if channel.startswith("#") or channel != "refund-approvals":
            _err("channel_unknown")

        def do():
            aid = f"ap{next(_ids)}"
            H["approvals"][aid] = {"subject": subject, "amount": amount, "status": "pending"}
            return {"approval_id": aid, "status": "pending"}
        return _once("teamchat_request_approval", idempotency_key, do)

    @mcp.tool()
    async def teamchat_get_approval(approval_id: str) -> dict[str, Any]:
        """Approval status."""
        return H["approvals"].get(approval_id) or _err("approval_not_found")

    @mcp.tool()
    async def teamchat_post(channel: str, text: str, idempotency_key: str) -> dict[str, Any]:
        """Post to a channel."""
        return _once("teamchat_post", idempotency_key, lambda: {"post_id": f"tp{next(_ids)}"})
