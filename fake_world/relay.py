"""Fake Sim Hours relay (tool names/inputs from the Factory contract v1 guide), for tests.

Test-only admin routes: POST /admin/enqueue (JSON item), GET /admin/replies.
Run: uv run uvicorn fake_world.relay:app --port 8901
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

KEY = os.environ.get("FAKE_RELAY_KEY", "swrelay.v1.fake-key")
mcp = MCPServer(name="fake-relay", version="0.0.1")
QUEUE: list[dict[str, Any]] = []
ACKS: list[str] = []
REPLIES: list[dict[str, Any]] = []
SENT: list[dict[str, Any]] = []


MAX_POLLS = int(os.environ.get("FAKE_MAX_POLLS", "4"))
_open_polls = 0
REFUSED = [0]


@mcp.tool()
async def endpoint_inbox_next(wait_s: int = 20) -> dict[str, Any]:
    """Wait for the next inbox item."""
    global _open_polls
    if _open_polls >= MAX_POLLS:
        REFUSED[0] += 1
        raise ToolError(json.dumps({"error": {"code": "relay_too_many_polls",
                                               "message": "at most N long-polls at once"}}))
    _open_polls += 1
    try:
        for _ in range(int(min(max(wait_s, 0), 25) * 10)):
            if QUEUE:
                return {"item": QUEUE.pop(0)}
            await asyncio.sleep(0.1)
        return {"item": None}
    finally:
        _open_polls -= 1


@mcp.tool()
async def endpoint_inbox_ack(message_id: str) -> dict[str, Any]:
    """Acknowledge an item."""
    ACKS.append(message_id)
    return {"acked": True}


@mcp.tool()
async def endpoint_reply(message_id: str, output: dict[str, Any] | None = None,
                         error: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reply to an item."""
    dup = any(r["message_id"] == message_id for r in REPLIES)
    REPLIES.append({"message_id": message_id, "output": output, "error": error})
    return {"status": "duplicate" if dup else "accepted"}


@mcp.tool()
async def run_webhook_send(run_id: str, webhook_id: str, type: str, data: dict[str, Any],
                           in_reply_to: str | None = None) -> dict[str, Any]:
    """Send a run webhook to Sim Hours."""
    SENT.append({"run_id": run_id, "webhook_id": webhook_id, "type": type, "data": data})
    return {"received": True, "duplicate": False}


_mcp_app = mcp.streamable_http_app(
    stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


async def app(scope, receive, send):
    if scope["type"] == "http" and scope["path"].startswith("/admin/"):
        if scope["path"] == "/admin/enqueue":
            body = b""
            while True:
                m = await receive()
                body += m.get("body", b"")
                if not m.get("more_body"):
                    break
            QUEUE.append(json.loads(body))
            out = b'{"ok":true}'
        else:
            out = json.dumps({"replies": REPLIES, "acks": ACKS, "sent": SENT,
                              "refused": REFUSED[0]}).encode()
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json")]})
        return await send({"type": "http.response.body", "body": out})
    if scope["type"] == "http":
        h = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if h.get("authorization") != f"Bearer {KEY}":
            await send({"type": "http.response.start", "status": 401, "headers": []})
            return await send({"type": "http.response.body", "body": b"bad key"})
    return await _mcp_app(scope, receive, send)
