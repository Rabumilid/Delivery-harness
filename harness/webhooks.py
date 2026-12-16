"""World -> app webhooks (approval.decided, refund.settled, ...).

Arrive either over HTTPS at POST /hooks/<product_id> (signed with world.webhook_secret, the URL we
give as release.webhook_url) or over relay as an inbox item of kind "webhook".
Deduplicated on webhook-id AND on the event's own id, persisted, then handed to the live app version
as an internal delivery (kind = event type) in the background.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from harness import events, router, store

_tasks: set[asyncio.Task] = set()


def event_key(envelope: dict[str, Any]) -> str | None:
    """Business identity of an event, independent of webhook-id (duplicates may get new ids)."""
    t = envelope.get("type")
    d = envelope.get("data") or {}
    if t == "approval.decided" and d.get("approval_id"):
        return f"approval.decided:{d['approval_id']}"
    if t == "refund.settled" and d.get("refund_id"):
        return f"refund.settled:{d['refund_id']}"
    for k in ("event_id", "id"):
        if envelope.get(k):
            return f"{t}:{envelope[k]}"
    return None


def product_for(run_id: str | None = None, product_id: str | None = None) -> str | None:
    if product_id:
        return product_id
    if run_id:
        r = store.query_one("SELECT product_id FROM orders WHERE run_id=? ORDER BY created LIMIT 1",
                            (run_id,))
        return r["product_id"] if r else None
    return None


def secret_for(product_id: str) -> str | None:
    for o in store.orders_for_product(product_id):
        s = (o.get("world") or {}).get("webhook_secret")
        if s:
            return s
    return None


def receive(envelope: dict[str, Any], webhook_id: str | None, product_id: str | None,
            source: str) -> dict[str, Any]:
    """Record once; hand new events to the app in the background. Always fast."""
    key = event_key(envelope) or f"webhook:{webhook_id}"
    new = store.record_world_event(webhook_id, key, product_id, envelope, source)
    events.log("webhook_in", source=source, webhook_id=webhook_id, event_key=key,
               type=envelope.get("type"), product_id=product_id, new=new)
    if new and product_id:
        t = asyncio.get_running_loop().create_task(_to_app(product_id, key, envelope))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)
    return {"received": True, "duplicate": not new}


async def _to_app(product_id: str, key: str, envelope: dict[str, Any]) -> None:
    body = {"product_id": product_id, "request_id": f"event:{key}",
            "kind": envelope.get("type", "webhook"),
            "virtual_now": envelope.get("timestamp"), "payload": envelope}
    for attempt in range(1, 30):
        route = router.get(product_id)
        if route:
            try:
                resp = await router.forward(route, body, timeout=120)
                store.mark_world_event_done(key, resp)
                events.log("webhook_to_app", event_key=key, status=resp.get("status"),
                           version=route["version"])
                return
            except Exception as e:
                events.log("webhook_to_app_error", event_key=key, attempt=attempt, error=repr(e))
        await asyncio.sleep(min(2 * attempt, 15))
    events.log("webhook_to_app_failed", event_key=key, level="ERROR")


def parse_body(raw: bytes) -> dict[str, Any] | None:
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def now() -> float:
    return time.time()
