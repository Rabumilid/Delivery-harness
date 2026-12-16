"""Tiny local fake of the world's MCP tools, for tests and local replays.

Tool names here are placeholders until notes/world_tools.json gives the real ones (Phase 2).
Env: FAKE_FACTORY_TOKEN, FAKE_APP_TOKEN, FAKE_503_FIRST (fail the first N POSTs with 503).
Run: uv run uvicorn fake_world.server:app --port 8900
"""
from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

FACTORY_TOKEN = os.environ.get("FAKE_FACTORY_TOKEN", "fake-factory-token-123")
APP_TOKEN = os.environ.get("FAKE_APP_TOKEN", "fake-app-token-456")

mcp = MCPServer(name="fake-halden-world", version="0.0.1")
CALLS: list[dict[str, Any]] = []


@mcp.tool()
async def view() -> dict[str, Any]:
    """Read-only view of the world state."""
    CALLS.append({"tool": "view"})
    return {"world": "fake", "virtual_now": "2026-11-20T09:00:00-05:00", "tickets_open": 0}


@mcp.tool()
async def helpdesk_get_ticket(ticket_id: str) -> dict[str, Any]:
    """Fetch one ticket."""
    CALLS.append({"tool": "helpdesk_get_ticket", "ticket_id": ticket_id})
    return {"ticket_id": ticket_id, "status": "open"}


class Gate:
    def __init__(self, app):
        self.app, self.fail_left = app, int(os.environ.get("FAKE_503_FIRST", "0"))

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            if h.get("authorization") not in (f"Bearer {FACTORY_TOKEN}", f"Bearer {APP_TOKEN}"):
                return await _resp(send, 401, b'{"error":"bad token"}')
            if scope["method"] == "POST" and self.fail_left > 0:
                self.fail_left -= 1
                return await _resp(send, 503, b'{"error":"service unavailable"}')
        return await self.app(scope, receive, send)


async def _resp(send, status, body):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


app = Gate(mcp.streamable_http_app(
    stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)))
