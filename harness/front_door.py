"""Factory contract v1 front door: MCP server at /mcp with describe, submit_order, order_status, deliver.

Run:  uv run uvicorn harness.front_door:app --host 127.0.0.1 --port 8700
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from harness import config, events, orders, router, store

mcp = MCPServer(name=config.HARNESS_NAME, version=config.HARNESS_VERSION)

_bg_tasks: set[asyncio.Task] = set()

DELIVER_BUDGET_S = 115.0  # contract deadline is 120 s for this scenario


def _spawn(coro) -> None:
    t = asyncio.get_running_loop().create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


# ------------------------------------------------------------------ tools

@mcp.tool()
async def describe() -> dict[str, Any]:
    """Describe this factory (contract v1)."""
    return {
        "contract_version": config.CONTRACT_VERSION,
        "name": config.HARNESS_NAME,
        "version": config.HARNESS_VERSION,
        "repo_url": config.REPO_URL,
        "harnesses": ["claude-code"],
        "models": [config.EXTRACT_MODEL],
    }


def _product_id_for(order_id: str) -> str:
    return "hrd-" + re.sub(r"[^A-Za-z0-9_-]", "-", order_id)[:60]


@mcp.tool()
async def submit_order(
    order_id: str,
    run_id: str,
    kind: str,
    client_name: str,
    request_text: str,
    world: dict[str, Any],
    virtual_now: str,
    product_id: str | None = None,
    model_gateway: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accept a new_product or change order. Real work runs in the background."""
    existing = store.get_order(order_id)
    if existing:
        return {"accepted": True, "product_id": existing["product_id"],
                "message": f"order {order_id} already received; state={existing['state']}"}
    if kind == "change" and not product_id:
        return {"accepted": False, "product_id": None,
                "message": "a change order needs the product_id it changes"}
    pid = product_id or _product_id_for(order_id)
    new = store.insert_order({
        "order_id": order_id, "run_id": run_id, "kind": kind, "product_id": pid,
        "client_name": client_name, "request_text": request_text, "world": world,
        "virtual_now": virtual_now, "model_gateway": model_gateway,
    })
    if new:
        events.log("order_accepted", order_id=order_id, run_id=run_id, order_kind=kind,
                   product_id=pid, virtual_now=virtual_now)
        _spawn(orders.run(order_id))
    return {"accepted": True, "product_id": pid,
            "message": f"order {order_id} accepted ({kind}); building in the background"}


@mcp.tool()
async def order_status(order_id: str) -> dict[str, Any]:
    """State of an order: queued|discovering|building|testing|deploying|live|failed."""
    o = store.get_order(order_id)
    if not o:
        return {"state": "failed", "stage": "unknown", "note": f"unknown order_id {order_id}",
                "release": None}
    return {"state": o["state"], "stage": o["stage"], "note": o["note"] or "",
            "release": o["release"]}


@mcp.tool()
async def deliver(
    product_id: str,
    request_id: str,
    kind: str,
    virtual_now: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Deliver one event (ticket, approval decision, settlement...) to the live product version."""
    t0 = time.monotonic()
    state, stored = store.claim_delivery(request_id, product_id, kind, virtual_now, payload)
    if state == "done":
        events.log("deliver_replay", request_id=request_id, product_id=product_id)
        return stored  # type: ignore[return-value]
    if state == "pending":
        while time.monotonic() - t0 < config.DELIVER_WAIT_S:
            await asyncio.sleep(0.5)
            d = store.get_delivery(request_id)
            if d and d["state"] == "done":
                events.log("deliver_replay", request_id=request_id, product_id=product_id,
                           waited_s=round(time.monotonic() - t0, 2))
                return json.loads(d["response_json"])
        raise RuntimeError(f"request {request_id} is still being processed; retry later")

    route = router.get(product_id)
    if route is None:
        resp = {"request_id": request_id, "status": "rejected", "served_by_version": None,
                "summary": f"unknown product_id {product_id}: no live version"}
        store.finish_delivery(request_id, resp)
        events.log("deliver_done", request_id=request_id, product_id=product_id, kind_=kind,
                   status="rejected", version=None, seconds=round(time.monotonic() - t0, 3))
        return resp
    body = {"product_id": product_id, "request_id": request_id, "kind": kind,
            "virtual_now": virtual_now, "payload": payload}
    try:
        resp = await router.forward(route, body, timeout=DELIVER_BUDGET_S - (time.monotonic() - t0))
    except Exception as e:
        store.release_delivery(request_id)  # let a retry run it again
        events.log("deliver_error", request_id=request_id, product_id=product_id,
                   version=route["version"], error=repr(e))
        raise RuntimeError(f"temporary failure handling {request_id}; please retry") from e
    resp["request_id"] = request_id
    store.finish_delivery(request_id, resp)
    events.log("deliver_done", request_id=request_id, product_id=product_id, kind_=kind,
               status=resp.get("status"), version=resp.get("served_by_version"),
               seconds=round(time.monotonic() - t0, 3))
    return resp


# ------------------------------------------------------------------ auth

def verify_request(headers: dict[str, str], body: bytes, secret: str,
                   now: float | None = None) -> tuple[bool, str]:
    if not secret:
        return False, "server has no SIMHOURS_SECRET configured"
    auth = headers.get("authorization", "")
    if not hmac.compare_digest(auth.encode(), f"Bearer {secret}".encode()):
        return False, "bad bearer token"
    sig = headers.get("x-simhours-signature", "")
    t, v1s = None, []
    for part in sig.split(","):
        k, _, v = part.strip().partition("=")
        if k == "t":
            t = v
        elif k == "v1":
            v1s.append(v)
    if not t or not v1s or not t.isdigit():
        return False, "malformed signature header"
    now = time.time() if now is None else now
    if abs(now - int(t)) > config.SIGNATURE_TOLERANCE_S:
        return False, "signature timestamp outside tolerance"
    expected = hmac.new(secret.encode(), t.encode() + b"." + body, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, v) for v in v1s):
        return False, "bad signature"
    return True, "ok"


def _summarize_rpc(body: bytes) -> dict[str, Any]:
    try:
        msg = json.loads(body)
    except Exception:
        return {"rpc": "unparseable"}
    if not isinstance(msg, dict):
        return {"rpc": "batch"}
    params = msg.get("params") or {}
    out = {"rpc_method": msg.get("method"), "rpc_id": msg.get("id")}
    if msg.get("method") == "tools/call":
        out["tool"] = params.get("name")
        args = params.get("arguments") or {}
        out["args"] = {k: args[k] for k in ("order_id", "request_id", "product_id", "kind",
                                            "virtual_now", "run_id") if k in args}
    return out


class AuthAndLog:
    """Pure ASGI wrapper: buffer the body, check bearer + HMAC, log, then replay the body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope["path"] in ("/healthz", "/healthz/"):
            return await _plain(send, 200, b'{"ok":true}')
        chunks = []
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body"):
                break
        body = b"".join(chunks)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        ok, why = verify_request(headers, body, config.simhours_secret())
        events.log("inbound", method=scope["method"], path=scope["path"], auth=why,
                   **_summarize_rpc(body))
        if not ok:
            return await _plain(send, 401, json.dumps({"error": why}).encode())

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


async def _plain(send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


_mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=False,  # SSE mode: keepalive pings keep long deliver calls alive through proxies
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
app = AuthAndLog(_mcp_app)
