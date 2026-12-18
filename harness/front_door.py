"""Factory contract v1 front door: MCP server at /mcp with describe, submit_order, order_status, deliver.

Run:  uv run uvicorn harness.front_door:app --host 127.0.0.1 --port 8700
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import logging
import random
import re
import sys
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from harness import config, events, orders, relay, router, samples, store, webhooks

log = logging.getLogger("front_door")

mcp = MCPServer(name=config.HARNESS_NAME, version=config.HARNESS_VERSION)

_bg_tasks: set[asyncio.Task] = set()

# which transport the current call came in on ("relay" is set by harness.relay)
transport: contextvars.ContextVar[str] = contextvars.ContextVar("transport", default="https")

def _spawn(coro) -> None:
    t = asyncio.get_running_loop().create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


# ------------------------------------------------------------------ tools

@mcp.tool()
async def describe() -> dict[str, Any]:
    """Describe this factory (contract v1)."""
    global _DESCRIBE
    if _DESCRIBE is None:          # a constant: never touches the DB or the network
        _DESCRIBE = {
            "contract_version": config.CONTRACT_VERSION,
            "name": config.HARNESS_NAME,
            "version": config.HARNESS_VERSION,
            "repo_url": config.REPO_URL,
            "harnesses": ["claude-code"],
            "models": [config.EXTRACT_MODEL],
        }
    return dict(_DESCRIBE)


_DESCRIBE: dict[str, Any] | None = None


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
    if existing:  # idempotent on order_id: exactly the first answer, never the current state
        return _accepted(order_id, existing["kind"], existing["product_id"])
    if kind == "change" and not product_id:
        return {"accepted": False, "product_id": None,
                "message": "a change order needs the product_id it changes"}
    pid = product_id or _product_id_for(order_id)
    new = store.insert_order({
        "order_id": order_id, "run_id": run_id, "kind": kind, "product_id": pid,
        "client_name": client_name, "request_text": request_text, "world": world,
        "virtual_now": virtual_now, "model_gateway": model_gateway,
        "transport": transport.get(),
    })
    if new:
        events.log("order_accepted", order_id=order_id, run_id=run_id, order_kind=kind,
                   product_id=pid, virtual_now=virtual_now)
        if kind != "change" and config.world_url_ok((world or {}).get("mcp_url")):
            config.run_lock_set(run_id or "", order_id)
        from harness.factory import run as factory_run
        if factory_run.enabled() and config.world_url_ok((world or {}).get("mcp_url")):
            # FACTORY_MODE=1 and a real world: generated product through the orchestrator.
            # A synthetic world (contract check) gets the minimal safe app at once, no models.
            _spawn(factory_run.run_order(order_id))
        else:
            _spawn(orders.run(order_id))
    return _accepted(order_id, kind, pid)


def _accepted(order_id: str, kind: str, product_id: str) -> dict[str, Any]:
    return {"accepted": True, "product_id": product_id,
            "message": f"order {order_id} accepted ({kind}); building in the background"}


@mcp.tool()
async def order_status(order_id: str) -> dict[str, Any]:
    """State of an order: queued|discovering|building|testing|deploying|live|failed."""
    o = store.get_order(order_id)
    if not o:
        return {"state": "failed", "stage": "unknown", "note": f"unknown order_id {order_id}"}
    rel = o["release"]
    version = rel.get("version") if isinstance(rel, dict) else rel
    out = {"state": o["state"], "stage": o["stage"] or "", "note": (o["note"] or "")[:2000]}
    if version:
        out["release"] = str(version)  # contract: a string such as "1.0.0", not an object
    return out


async def _work(request_id: str, route: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Forward to the app, retrying transient failures until BACKGROUND_WORK_S. Records the
    outcome in deliveries.final_json whether or not the door is still waiting for it."""
    t0 = time.monotonic()
    delay, attempt = 0.5, 0
    while True:
        attempt += 1
        try:
            resp = await router.forward(route, body, timeout=120.0)
            resp["request_id"] = request_id
            store.record_final(request_id, resp)
            events.log("deliver_work_done", request_id=request_id, version=route["version"],
                       status=resp.get("status"), attempts=attempt,
                       seconds=round(time.monotonic() - t0, 3))
            return resp
        except Exception as e:
            events.log("deliver_work_error", request_id=request_id, version=route["version"],
                       attempt=attempt, error=repr(e)[:500])
            if time.monotonic() - t0 > config.BACKGROUND_WORK_S:
                fail = {"request_id": request_id, "status": "failed", "error": repr(e)[:500],
                        "served_by_version": route["version"]}
                store.record_final(request_id, fail)
                events.log("deliver_work_failed", request_id=request_id, level="ERROR")
                return fail
            await asyncio.sleep(delay * (0.5 + random.random()))
            delay = min(delay * 2, 10.0)
            route = router.get(body["product_id"]) or route  # a switch may have happened


def _deferred(request_id: str, version: str | None, why: str) -> dict[str, Any]:
    out = {"request_id": request_id, "status": "deferred", "summary": why}
    if version:
        out["served_by_version"] = version
    return out


DELIVER_STATUSES = ("handled", "deferred", "rejected")
DELIVER_KEYS = {"request_id", "status", "served_by_version", "summary"}


def deliver_out(resp: Any, request_id: Any) -> dict[str, Any]:
    """Every deliver answer, on every path: {request_id, status: handled|deferred|rejected,
    served_by_version?: str, summary?: str <= 2000}. Optional fields are omitted, never null;
    nothing else is sent. Anything off-schema is logged and coerced (an unknown status -> rejected)."""
    r = resp if isinstance(resp, dict) else {}
    status = r.get("status")
    problems = []
    if status not in DELIVER_STATUSES:
        problems.append(f"status {status!r}")
        status = "rejected"
    out: dict[str, Any] = {"request_id": str(request_id if request_id is not None else r.get("request_id") or ""),
                           "status": status}
    v = r.get("served_by_version")
    if v not in (None, ""):
        out["served_by_version"] = str(v)
    s = r.get("summary")
    if s in (None, "") and problems:
        s = r.get("error") or "could not complete this request"
    if s not in (None, ""):
        out["summary"] = str(s)[:2000]
    extra = sorted(set(r) - DELIVER_KEYS)
    if problems or extra or any(r.get(k) is None for k in ("served_by_version", "summary") if k in r):
        events.log("deliver_schema_coerced", request_id=out["request_id"], problems=problems, dropped=extra)
    return out


@mcp.tool()
async def deliver(
    product_id: str,
    request_id: str,
    kind: str,
    virtual_now: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Deliver one event (ticket, approval decision, settlement...) to the live product version."""
    try:
        resp = await _deliver(product_id, request_id, kind, virtual_now, payload)
    except Exception as e:   # never a tool error: a short rejected answer
        events.log("deliver_error", request_id=request_id, product_id=product_id, error=repr(e)[:300],
                   level="ERROR")
        resp = {"status": "rejected", "summary": f"could not process this request ({type(e).__name__})"}
    return deliver_out(resp, request_id)


async def _deliver(product_id: str, request_id: str, kind: str, virtual_now: str,
                   payload: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    state, stored = store.claim_delivery(request_id, product_id, kind, virtual_now, payload)
    if state == "done":
        events.log("deliver_replay", request_id=request_id, product_id=product_id)
        return stored  # type: ignore[return-value]
    if state == "pending":  # same request_id in flight: wait for its answer
        while time.monotonic() - t0 < config.DELIVER_WAIT_S:
            await asyncio.sleep(0.25)
            d = store.get_delivery(request_id)
            if d and d["state"] == "done":
                events.log("deliver_replay", request_id=request_id, product_id=product_id,
                           waited_s=round(time.monotonic() - t0, 2))
                return json.loads(d["response_json"])
        return _deferred(request_id, None, "this request is already being processed")

    route = router.get(product_id)
    if route is None:
        resp = {"request_id": request_id, "status": "rejected",
                "summary": f"unknown product_id {product_id}: no live version"}
        store.finish_delivery(request_id, resp)
        events.log("deliver_done", request_id=request_id, product_id=product_id, kind_=kind,
                   status="rejected", version=None, seconds=round(time.monotonic() - t0, 3))
        return resp
    body = {"product_id": product_id, "request_id": request_id, "kind": kind,
            "virtual_now": virtual_now, "payload": payload}
    task = asyncio.get_running_loop().create_task(_work(request_id, route, body))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    budget = config.DELIVER_BUDGET_S - (time.monotonic() - t0)
    background = False
    try:
        resp = await asyncio.wait_for(asyncio.shield(task), timeout=max(0.1, budget))
        if resp.get("status") == "failed":  # cannot happen inside the budget; be safe
            raise asyncio.TimeoutError
    except asyncio.TimeoutError:
        background = True
        resp = _deferred(request_id, route["version"],
                         f"{kind} received; still working on it, will finish in the background")
    store.finish_delivery(request_id, resp, background=background)
    events.log("deliver_done", request_id=request_id, product_id=product_id, kind_=kind,
               status=resp.get("status"), version=resp.get("served_by_version"),
               background=background, seconds=round(time.monotonic() - t0, 3))
    return resp


async def _resume_background_work() -> None:
    rows = store.recover_deliveries_on_startup()
    for r in rows:
        route = router.get(r["product_id"])
        if not route:
            continue
        body = {"product_id": r["product_id"], "request_id": r["request_id"], "kind": r["kind"],
                "virtual_now": r["virtual_now"], "payload": json.loads(r["payload_json"])}
        events.log("deliver_resume", request_id=r["request_id"])
        _spawn(_work(r["request_id"], route, body))


async def _resume_orders() -> None:
    """A door restart must not strand a build: re-run unfinished new_product orders
    (snapshot and discovery are resumable; versions.start reuses a healthy process)."""
    from harness import orders
    from harness.factory import run as factory_run
    if factory_run.enabled():
        for r in store.query("SELECT order_id, kind, state, world_json FROM orders "
                             "WHERE state NOT IN ('live', 'failed')"):
            real = config.world_url_ok((json.loads(r["world_json"] or "{}") or {}).get("mcp_url"))
            events.log("order_resume", order_id=r["order_id"], state=r["state"], factory=real)
            if real:
                _spawn(factory_run.run_order(r["order_id"]))
            elif r["kind"] != "change":
                _spawn(orders.run(r["order_id"]))
        return
    for r in store.query("SELECT order_id, kind, state FROM orders "
                         "WHERE state NOT IN ('live', 'failed')"):
        if r["kind"] == "change":
            continue
        events.log("order_resume", order_id=r["order_id"], state=r["state"])
        _spawn(orders.run(r["order_id"]))


def _startup_checks() -> None:
    if not config.simhours_secret() and not all(config.relay_settings()):
        msg = ("SIMHOURS_SECRET is missing: set it in .env (or the environment). "
               "Every request will be rejected with 401 until it is set.")
        log.error(msg)
        print(f"ERROR: {msg}", file=sys.stderr, flush=True)
        events.log("config_error", level="ERROR", message=msg)
    events.log("front_door_start", version=config.HARNESS_VERSION,
               response_mode=config.RESPONSE_MODE, deliver_budget_s=config.DELIVER_BUDGET_S)


# ------------------------------------------------------------------ auth

def verify_request(headers: dict[str, str], body: bytes, secret: str,
                   now: float | None = None) -> tuple[bool, str]:
    if not secret:
        return False, "server has no SIMHOURS_SECRET configured"
    if "webhook-signature" in headers:  # Standard Webhooks (what Sim Hours documents)
        return verify_standard_webhooks(headers, body, secret)
    if "x-simhours-signature" in headers:
        return verify_legacy(headers, body, secret, now)
    return False, ("unsigned request: Sim Hours signs every call with Standard Webhooks "
                   "(webhook-id, webhook-timestamp, webhook-signature)")


def verify_standard_webhooks(headers: dict[str, str], body: bytes,
                             secret: str) -> tuple[bool, str]:
    """webhook-id / webhook-timestamp / webhook-signature: "v1,<base64 HMAC-SHA256 of
    id.timestamp.body>"; key = base64 after whsec_. Library checks the 5 min tolerance."""
    try:
        Webhook(secret).verify(body, headers, json_parse=False)
    except WebhookVerificationError as e:
        return False, f"standard-webhooks: {e}"
    except Exception as e:  # e.g. secret not valid base64
        return False, f"standard-webhooks: cannot verify ({type(e).__name__})"
    return True, "ok: standard-webhooks v1"


def verify_legacy(headers: dict[str, str], body: bytes, secret: str,
                  now: float | None = None) -> tuple[bool, str]:
    """Brief's form: Authorization: Bearer <secret> + X-SimHours-Signature: t=..,v1=<hex>."""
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
    for i, v in enumerate(v1s):
        if hmac.compare_digest(expected, v.lower()):
            return True, f"ok: v1[{i}] of {len(v1s)} matched HMAC-SHA256(secret, t.body)"
    return False, "bad signature"


def signature_shape(headers: dict[str, str]) -> dict[str, Any]:
    """Shape of the auth headers for the log: key names and lengths only, never values."""
    sig = headers.get("x-simhours-signature", "")
    keys = [p.strip().partition("=")[0] for p in sig.split(",") if p.strip()]
    sig_headers = sorted(k for k in headers if "signature" in k or k.startswith("x-simhours")
                         or k.startswith("webhook-"))
    if "webhook-signature" in headers:
        keys = [p.partition(",")[0] for p in headers["webhook-signature"].split(" ") if p]
    auth = headers.get("authorization", "")
    return {"sig_keys": keys, "sig_headers": sig_headers,
            "auth_scheme": auth.split(" ", 1)[0] if auth else None,
            "v1_hex_len": [len(p.partition("=")[2]) for p in sig.split(",")
                           if p.strip().startswith("v1=")]}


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
        if scope["type"] == "lifespan":
            async def lifespan_receive():
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    _startup_checks()
                    _spawn(_resume_background_work())
                    _spawn(_resume_orders())
                    if relay.start():
                        print("relay: polling Sim Hours inbox", file=sys.stderr, flush=True)
                elif msg["type"] == "lifespan.shutdown":
                    relay.stop()
                return msg
            return await self.app(scope, lifespan_receive, send)
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope["path"] in ("/healthz", "/healthz/"):
            return await _plain(send, 200, json.dumps({"ok": True, "relay": relay.status()}).encode())
        if scope["path"].startswith("/hooks/"):
            return await _world_webhook(scope, receive, send)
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
        secret = config.simhours_secret()
        ok, why = verify_request(headers, body, secret)
        challenge = headers.get("webhook-challenge")
        if challenge and secret:
            events.log("inbound_challenge", method=scope["method"], path=scope["path"],
                       auth=why, sig=signature_shape(headers))
            try:
                answer = Webhook(secret).endpoint_verification_response(challenge)
            except Exception as e:
                answer = None
                events.log("challenge_error", error=repr(e))
            if answer and (not ok or not body.strip()):
                return await _plain(send, 200, b'{"ok":true}',
                                    [(b"webhook-challenge-response", answer.encode())])
            if answer:
                send = _add_header(send, b"webhook-challenge-response", answer.encode())
        events.log("inbound", method=scope["method"], path=scope["path"], auth=why,
                   sig=signature_shape(headers), **_summarize_rpc(body))
        if not ok:
            return await _plain(send, 401, json.dumps({"error": why}).encode())
        try:
            samples.save(body)
        except Exception as e:  # never let sampling break a call
            events.log("payload_sample_error", error=repr(e))

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        webhook_id = headers.get("webhook-id")
        if not webhook_id or scope["method"] != "POST":
            return await self.app(scope, replay, send)
        await _once_per_webhook_id(webhook_id, body, self.app, scope, replay, send)


async def _read_body(receive) -> bytes | None:
    chunks = []
    while True:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            return None
        chunks.append(msg.get("body", b""))
        if not msg.get("more_body"):
            return b"".join(chunks)


async def _world_webhook(scope, receive, send) -> None:
    """POST /hooks/<product_id>: world -> app webhooks, signed with that run's webhook_secret."""
    body = await _read_body(receive)
    if body is None:
        return
    product_id = scope["path"][len("/hooks/"):].strip("/")
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
    secret = webhooks.secret_for(product_id) if product_id else None
    if scope["method"] != "POST" or not secret:
        events.log("webhook_rejected", product_id=product_id, reason="unknown product or method")
        return await _plain(send, 404, b'{"error":"unknown product"}')
    ok, why = verify_standard_webhooks(headers, body, secret)
    envelope = webhooks.parse_body(body)
    if not ok or envelope is None:
        events.log("webhook_rejected", product_id=product_id, reason=why)
        return await _plain(send, 401, json.dumps({"error": why}).encode())
    try:
        samples.save_raw(f"webhook.{envelope.get('type')}", envelope)
    except Exception:
        pass
    out = webhooks.receive(envelope, headers.get("webhook-id"), product_id, "https")
    return await _plain(send, 200, json.dumps(out).encode())


def _rpc_request(body: bytes) -> dict[str, Any]:
    try:
        msg = json.loads(body)
        return msg if isinstance(msg, dict) else {}
    except Exception:
        return {}


def _rpc_reply_from(content_type: str, raw: bytes) -> dict[str, Any] | None:
    """The JSON-RPC response inside a JSON or SSE body (pings and notifications skipped)."""
    candidates: list[Any] = []
    if "application/json" in content_type:
        try:
            candidates = [json.loads(raw)]
        except Exception:
            return None
    elif "text/event-stream" in content_type:
        for line in raw.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                try:
                    candidates.append(json.loads(line[5:].strip()))
                except Exception:
                    pass
    for c in candidates:
        if isinstance(c, dict) and "id" in c and ("result" in c or "error" in c):
            return c
    return None


async def _once_per_webhook_id(webhook_id: str, body: bytes, app, scope, receive, send) -> None:
    """Never act twice on a webhook-id: the first JSON-RPC result is stored and answered again
    (as JSON, with the repeat's JSON-RPC id) for any repeat."""
    req = _rpc_request(body)
    tool = (req.get("params") or {}).get("name") if req.get("method") == "tools/call" else None
    state, stored = store.claim_message(webhook_id, req.get("method"), tool)
    t0 = time.monotonic()
    while state == "pending" and time.monotonic() - t0 < config.DELIVER_WAIT_S + 10:
        await asyncio.sleep(0.25)
        m = store.get_message(webhook_id)
        if m and m["state"] == "done":
            state, stored = "done", m
    if state == "pending":
        return await _plain(send, 503, b'{"error":"first delivery of this webhook-id is still '
                                       b'running"}')
    if state == "done":
        events.log("webhook_id_replay", webhook_id=webhook_id, tool=tool,
                   waited_s=round(time.monotonic() - t0, 2))
        rpc = json.loads(stored["rpc_json"]) if stored and stored["rpc_json"] else None
        if rpc is None:
            return await _plain(send, stored["status"] or 202, b"")
        if "id" in req:
            rpc = {**rpc, "id": req["id"]}
        return await _plain(send, 200, json.dumps(rpc).encode())

    status, ctype, chunks = 500, "", []

    async def capture(msg):
        nonlocal status, ctype
        if msg["type"] == "http.response.start":
            status = msg["status"]
            for k, v in msg.get("headers", []):
                if k.lower() == b"content-type":
                    ctype = v.decode("latin-1").lower()
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))
        await send(msg)

    try:
        await app(scope, receive, capture)
    except BaseException:
        store.drop_message(webhook_id)
        raise
    rpc = _rpc_reply_from(ctype, b"".join(chunks))
    if status >= 500 or (status == 200 and rpc is None and "id" in req):
        store.drop_message(webhook_id)  # nothing usable to replay; let a repeat run it
    else:
        store.finish_message(webhook_id, status, rpc)


async def _plain(send, status: int, body: bytes, extra_headers: list | None = None) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), *(extra_headers or [])]})
    await send({"type": "http.response.body", "body": body})


def _add_header(send, name: bytes, value: bytes):
    async def wrapped(msg):
        if msg["type"] == "http.response.start":
            msg = {**msg, "headers": [*msg.get("headers", []), (name, value)]}
        await send(msg)
    return wrapped


_mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    # sse: keepalive pings keep long calls alive through proxies; json: plain JSON bodies
    json_response=config.RESPONSE_MODE == "json",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
app = AuthAndLog(_mcp_app)
