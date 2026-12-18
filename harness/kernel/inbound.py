"""Events from the app to the world's inbound_url, signed with inbound_secret (Standard Webhooks:
webhook-id, webhook-timestamp, webhook-signature "v1,<base64 HMAC-SHA256(secret, id.ts.body)>").
The webhook-id is derived from the event's business key, so a retried send is recognisably the same."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

import httpx

from harness.signed_client import standard_webhook_headers


def inbound_request(secret: str, event_type: str, data: dict[str, Any], *, business_key: str,
                    when: datetime | None = None) -> tuple[bytes, dict[str, str]]:
    ts = when or datetime.now(timezone.utc)
    body = json.dumps({"type": event_type, "timestamp": ts.isoformat(), "data": data},
                      separators=(",", ":"), sort_keys=True).encode()
    msg_id = "msg_" + hashlib.sha256(business_key.encode()).hexdigest()[:32]
    headers = standard_webhook_headers(secret, body, msg_id=msg_id)
    headers["content-type"] = "application/json"
    return body, headers


async def send_inbound(url: str, secret: str, event_type: str, data: dict[str, Any], *,
                       business_key: str, when: datetime | None = None,
                       client: httpx.AsyncClient | None = None, timeout_s: float = 10.0) -> int:
    body, headers = inbound_request(secret, event_type, data, business_key=business_key, when=when)
    if client is not None:
        r = await client.post(url, content=body, headers=headers, timeout=timeout_s)
        return r.status_code
    async with httpx.AsyncClient(timeout=timeout_s) as c:
        r = await c.post(url, content=body, headers=headers)
        return r.status_code
