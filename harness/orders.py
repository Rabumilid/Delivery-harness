"""Background order pipeline.

Now: read-only world snapshot, then the stub app is started and routed so deliveries get an
answer. A guard refuses mark_build_complete while the live version is the stub app.
"""
from __future__ import annotations

import traceback
from typing import Any

from harness import events, router, store, versions, world

STUB_VERSION = "0.1.0"


def is_real_halden_order(o: dict[str, Any]) -> bool:
    text = f"{o.get('client_name') or ''} {o.get('request_text') or ''}".lower()
    return "halden" in text


async def live_version_is_real(product_id: str) -> tuple[bool, str]:
    route = router.get(product_id)
    if not route:
        return False, "no live version is routed"
    h = await versions.health(route["port"])
    if not h:
        return False, f"live version {route['version']} is not healthy"
    if h.get("stub") is not False:
        return False, f"live version {route['version']} is the stub app"
    return True, f"live version {route['version']}"


async def mark_build_complete(o: dict[str, Any], release: dict[str, Any]) -> bool:
    """Guarded. Refuses (order -> failed) unless a real, non-stub version is live."""
    ok, why = await live_version_is_real(o["product_id"])
    if not ok or not is_real_halden_order(o):
        reason = why if not ok else "order is not a Halden Trail order"
        note = f"refusing mark_build_complete: {reason}"
        events.log("guard_refused", order_id=o["order_id"], action="mark_build_complete",
                   reason=reason, level="ERROR")
        store.update_order(o["order_id"], state="failed", stage="mark_build_complete", note=note)
        return False
    # Phase 5: call the world's mark_build_complete with the real tool name/schema.
    raise NotImplementedError("mark_build_complete world call arrives in Phase 5")


async def run(order_id: str) -> None:
    o = store.get_order(order_id)
    if not o:
        return
    try:
        store.update_order(order_id, state="discovering", stage="world_snapshot",
                           note="reading world tools (read-only)")
        snap = await world.snapshot(order_id, o.get("world") or {})
        if o["kind"] == "change":
            store.update_order(order_id, state="failed", stage="change",
                               note="change orders are not implemented yet (Phase 4)")
            return
        pid = o["product_id"]
        store.update_order(order_id, state="deploying", stage="start_version",
                           note=f"snapshot tools: {len(snap.get('factory_tools', []))} factory, "
                                f"{len(snap.get('app_tools', []))} app")
        port = await versions.start(pid, STUB_VERSION)
        router.switch(pid, STUB_VERSION, port, order_id)
        release = {"product_id": pid, "version": STUB_VERSION}
        store.update_order(order_id, release=release)
        await mark_build_complete(store.get_order(order_id), release)  # type: ignore[arg-type]
    except Exception as e:
        store.update_order(order_id, state="failed", stage="error", note=repr(e)[:500])
        events.log("order_failed", order_id=order_id, error=traceback.format_exc())
