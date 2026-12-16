"""The contract-check world's real tool names and enums (notes/worlds/check-order-1)."""
import asyncio

import pytest

from app import worldapi as api


class FakeW:
    def __init__(self, tools):
        self.tools = tools
        self.calls = []

    async def list_tools(self):
        return list(self.tools.values())

    async def arg_names(self, tool):
        s = self.tools[tool]["inputSchema"]
        return list(s.get("required") or []), list(s["properties"])

    async def call(self, tool, args, deadline_s=30.0):
        self.calls.append((tool, args))
        return {"ok": True}


def schema(props, req, enums=None):
    p = {k: {"type": "string"} for k in props}
    for k, e in (enums or {}).items():
        p[k]["enum"] = e
    return {"inputSchema": {"type": "object", "properties": p, "required": req}}


@pytest.fixture(autouse=True)
def _isolated_notes(monkeypatch, tmp_path):
    from harness import config
    monkeypatch.setattr(config, "NOTES_DIR", tmp_path / "notes")


CHECK = {
    "payments_get": schema(["order_id"], ["order_id"]),
    "payments_issue_credit": schema(["order_id", "amount", "reason", "idempotency_key"],
                                    ["amount", "idempotency_key", "order_id", "reason"]),
    "helpdesk_set_status": schema(["ticket_id", "status", "idempotency_key"],
                                  ["idempotency_key", "status", "ticket_id"],
                                  {"status": ["open", "pending", "solved", "closed"]}),
}


def test_aliases_and_status_enum():
    w = FakeW(CHECK)
    asyncio.run(api.call(w, "payments_get_order", order_id="CKO-1"))
    asyncio.run(api.call(w, "payments_credit", order_id="CKO-1", amount=500, reason="r",
                         idempotency_key="k", line_id="L1", customer="c"))
    asyncio.run(api.call(w, "helpdesk_set_status", ticket_id="CK-1", status="with_person",
                         idempotency_key="k2"))
    asyncio.run(api.call(w, "helpdesk_set_status", ticket_id="CK-1", status="waiting_on_customer",
                         idempotency_key="k3"))
    assert w.calls[0] == ("payments_get", {"order_id": "CKO-1"})
    assert w.calls[1] == ("payments_issue_credit", {"order_id": "CKO-1", "amount": 500,
                                                    "reason": "r", "idempotency_key": "k"})
    assert w.calls[2][1]["status"] == "open" and w.calls[3][1]["status"] == "pending"


def test_unoffered_tool_is_unfillable():
    with pytest.raises(api.Unfillable):
        asyncio.run(api.call(FakeW(CHECK), "helpdesk_note", ticket_id="T", body="x"))


def test_find_orders_order_ids_shape():
    assert api.parse_order_list({"order_ids": ["HT-1", "HT-2"]}) == [{"order_id": "HT-1"}, {"order_id": "HT-2"}]
    assert api.parse_order_list({"order_ids": []}) == []


def test_error_payload_raises():
    class W(FakeW):
        async def call(self, tool, args, deadline_s=30.0):
            return {"error": "order_unknown"}
    with pytest.raises(api.WorldError):
        asyncio.run(api.call(W({"payments_get": schema(["order_id"], ["order_id"])}),
                             "payments_get_order", order_id="X"))
