"""Background order pipeline. Phase 1: start a stub app version and route to it (no world calls yet)."""
from __future__ import annotations

import traceback

from harness import events, router, store, versions


async def run(order_id: str) -> None:
    o = store.get_order(order_id)
    if not o:
        return
    try:
        pid = o["product_id"]
        store.update_order(order_id, state="deploying", stage="start_version",
                           note="phase-1 stub pipeline")
        version = "0.1.0"
        port = await versions.start(pid, version)
        router.switch(pid, version, port, order_id)
        store.update_order(order_id, state="live", stage="routed",
                           note=f"stub version {version} on port {port}",
                           release={"product_id": pid, "version": version})
        events.log("order_live", order_id=order_id, product_id=pid, version=version)
    except Exception as e:
        store.update_order(order_id, state="failed", stage="error", note=repr(e)[:500])
        events.log("order_failed", order_id=order_id, error=traceback.format_exc())
