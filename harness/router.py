"""product_id -> live version (port). Atomic switch; every answer carries served_by_version."""
from __future__ import annotations

import time
from typing import Any

import httpx

from harness import events, store


def get(product_id: str) -> dict[str, Any] | None:
    r = store.query_one("SELECT * FROM routes WHERE product_id=?", (product_id,))
    return dict(r) if r else None


def switch(product_id: str, version: str, port: int, order_id: str | None = None) -> str | None:
    """Point product_id at (version, port) in one transaction. Returns the previous version."""
    with store.tx() as c:
        old = c.execute("SELECT version FROM routes WHERE product_id=?", (product_id,)).fetchone()
        c.execute("INSERT OR REPLACE INTO routes VALUES (?,?,?,?,?)",
                  (product_id, version, port, order_id, time.time()))
    prev = old["version"] if old else None
    events.log("route_switch", product_id=product_id, from_version=prev, to_version=version,
               port=port)
    return prev


async def forward(route: dict[str, Any], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    """POST the delivery to the version the route points at *now* (pinned for this request)."""
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(f"http://127.0.0.1:{route['port']}/deliver", json=body)
        r.raise_for_status()
        resp = r.json()
    resp["served_by_version"] = route["version"]
    return resp
