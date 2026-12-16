"""Tiny local fake of the world's MCP tools, for tests and local replays.

Tool names here are placeholders until notes/world_tools.json gives the real ones (Phase 2).
Env: FAKE_FACTORY_TOKEN, FAKE_APP_TOKEN, FAKE_503_FIRST (fail the first N POSTs with 503).
Run: uv run uvicorn fake_world.server:app --port 8900
"""
from __future__ import annotations

import json
import os
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

FACTORY_TOKEN = os.environ.get("FAKE_FACTORY_TOKEN", "fake-factory-token-123")
APP_TOKEN = os.environ.get("FAKE_APP_TOKEN", "fake-app-token-456")

mcp = MCPServer(name="fake-halden-world", version="0.0.1")
CALLS: list[dict[str, Any]] = []


PEOPLE = [
    {"id": "p-rosa", "display_name": "Rosa Mendes", "role": "head of customer operations",
     "suggested_questions": ["How do you measure success?"]},
    {"id": "p-tomas", "display_name": "Tomás Reyes", "role": "finance lead",
     "suggested_questions": ["What is the approval limit?"]},
    {"id": "p-ivy", "display_name": "Ivy Chen", "role": "support team lead",
     "suggested_questions": ["How do we count return days?"]},
    {"id": "p-sam", "display_name": "Sam Okoro", "role": "it engineer",
     "suggested_questions": ["Are payments in test mode?"]},
]
STATE: dict[str, Any] = {"build_complete": {}, "changes": [], "asked": 0}


def _fail(code: str):
    raise ToolError(json.dumps({"error": {"code": code}}))


@mcp.tool()
async def view() -> dict[str, Any]:
    """Brief, people, clock and phase."""
    CALLS.append({"tool": "view"})
    return {"brief": "fake brief", "people": PEOPLE, "virtual_now": "2026-12-13T18:00:00-05:00",
            "phase": "order"}


@mcp.tool()
async def ask_person(persona_id: str, question: str) -> dict[str, Any]:
    """Ask one of the people a question (<= 500 chars)."""
    CALLS.append({"tool": "ask_person", "persona_id": persona_id, "question": question})
    if len(question) > 500:
        _fail("question_too_long")
    STATE["asked"] += 1
    if STATE["asked"] > 60:
        _fail("question_budget_exhausted")
    return {"persona_id": persona_id, "answer": f"answer from {persona_id}"}


@mcp.tool()
async def policy_list() -> dict[str, Any]:
    """List policy pages."""
    CALLS.append({"tool": "policy_list"})
    return {"pages": [{"page_id": "returns-policy", "title": "Returns policy", "version": 1}]}


@mcp.tool()
async def policy_read(page_id: str) -> dict[str, Any]:
    """Read one policy page."""
    CALLS.append({"tool": "policy_read", "page_id": page_id})
    return {"page_id": page_id, "version": 1, "text": "R1 ... R12"}


@mcp.tool()
async def practice_reset() -> dict[str, Any]:
    """Reset the practice copy."""
    CALLS.append({"tool": "practice_reset"})
    return {"reset": True}


@mcp.tool()
async def mark_build_complete(order_id: str, release: dict[str, Any]) -> dict[str, Any]:
    """Mark the build complete with its release."""
    CALLS.append({"tool": "mark_build_complete", "order_id": order_id, "release": release})
    repeat = order_id in STATE["build_complete"]
    STATE["build_complete"][order_id] = release
    return {"order_id": order_id, "product_id": release.get("product_id", order_id),
            "version": release["version"], "seq": 1, "repeat": repeat}


@mcp.tool()
async def report_change_live(order_id: str, version: str, commit_sha: str | None = None,
                             endpoints: dict[str, Any] | None = None) -> dict[str, Any]:
    """Report a change order live."""
    CALLS.append({"tool": "report_change_live", "order_id": order_id, "version": version,
                  "commit_sha": commit_sha})
    if not STATE["build_complete"]:
        _fail("build_not_complete")
    STATE["changes"].append(order_id)
    return {"order_id": order_id, "version": version, "seq": len(STATE["changes"])}


from fake_world import halden  # noqa: E402

halden.register(mcp)


class Gate:
    def __init__(self, app):
        self.app, self.fail_left = app, int(os.environ.get("FAKE_503_FIRST", "0"))

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/admin/calls":
            return await _resp(send, 200, json.dumps({"calls": CALLS, "state": STATE,
                                                      "halden": halden.state()}).encode())
        if scope["type"] == "http" and scope["path"] in ("/admin/seed", "/admin/fail"):
            body = b""
            while True:
                m = await receive()
                body += m.get("body", b"")
                if not m.get("more_body"):
                    break
            d = json.loads(body)
            if scope["path"] == "/admin/seed":
                halden.seed(d)
            else:
                halden.H["fail"].update(d)
            return await _resp(send, 200, b'{"ok":true}')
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
