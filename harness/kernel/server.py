"""Generic product app: one process per product version, running a domain pack in the kernel.

    uvicorn harness.kernel.server:app      env: APP_PACK_DIR, APP_PRODUCT_ID, APP_VERSION,
                                                KERNEL_DB (default var/kernel.db),
                                                APP_FAKE_WORLD (tests/gate only: JSON world file)

The front door forwards POST /deliver {kind, payload, request_id, product_id, virtual_now}.
Webhooks arrive the same way with kind = event type and payload = {type, timestamp, data}.
A background task drains the kernel's retry queue every few seconds."""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from harness import config, events
from harness.kernel.pack import load_pack
from harness.kernel.state import KernelStore

VERSION = os.environ.get("APP_VERSION", "dev")
PRODUCT_ID = os.environ.get("APP_PRODUCT_ID", "dev")
PACK_DIR = os.environ.get("APP_PACK_DIR", "")
DRAIN_EVERY_S = float(os.environ.get("KERNEL_DRAIN_S", "5"))

_state: dict[str, Any] = {}


def _fake_world(path: str) -> Any:
    from harness.kernel.fakeworld import FakeWorld
    doc = json.loads(Path(path).read_text())
    return FakeWorld(doc["tools"], doc.get("data") or {}, writes=set(doc.get("writes") or []))


class _LiveWorld:
    """Lazily connected app-token world client (connecting costs seconds)."""

    def __init__(self, mcp_url: str, token: str):
        from harness.world import WorldClient
        self.client = WorldClient(mcp_url, token, label=f"app:{PRODUCT_ID}")
        self.tools: dict[str, dict[str, Any]] = {}

    async def load_tools(self) -> None:
        if not self.tools:
            self.tools = {t["name"]: t for t in await self.client.list_tools()}

    async def call(self, tool: str, args: dict[str, Any] | None = None, **_: Any) -> Any:
        return await self.client.call(tool, args or {}, deadline_s=20)


def _world_for(product_id: str) -> tuple[str, str] | None:
    from harness import store
    for o in store.orders_for_product(product_id):
        w = o.get("world") or {}
        if o["kind"] != "change" and config.world_url_ok(w.get("mcp_url")) and w.get("app_token"):
            return w["mcp_url"], w["app_token"]
    return None


async def _kernel():
    if "kernel" in _state:
        return _state["kernel"]
    from harness.kernel.runtime import Kernel
    pack = load_pack(Path(PACK_DIR))
    if os.environ.get("APP_FAKE_WORLD"):
        world = _fake_world(os.environ["APP_FAKE_WORLD"])
    else:
        found = _world_for(PRODUCT_ID)
        if not found:
            raise RuntimeError("no live world for this product")
        world = _LiveWorld(*found)
        await world.load_tools()
    store = KernelStore(os.environ.get("KERNEL_DB", str(config.VAR_DIR / "kernel.db")))
    _state["kernel"] = Kernel(pack, PRODUCT_ID, world, store)
    return _state["kernel"]


async def _drain_loop() -> None:
    while True:
        await asyncio.sleep(DRAIN_EVERY_S)
        try:
            if "kernel" in _state:
                await _state["kernel"].drain_retries()
        except Exception as e:   # keep draining; never kill the app
            events.log("kernel.drain_error", product=PRODUCT_ID, error=f"{type(e).__name__}: {e}"[:300])


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(_drain_loop())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    ok = bool(PACK_DIR) and Path(PACK_DIR, "mold.yaml").exists()
    return {"ok": ok, "version": VERSION, "product_id": PRODUCT_ID, "stub": False, "kernel": True}


def _vnow(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None


@app.post("/deliver")
async def deliver(body: dict):
    kind = str(body.get("kind") or "")
    payload = body.get("payload") or {}
    rid = str(body.get("request_id") or "")
    out = {"request_id": rid or None, "served_by_version": VERSION}
    try:
        k = await _kernel()
    except Exception as e:
        events.log("kernel.start_error", product=PRODUCT_ID, error=f"{type(e).__name__}: {e}"[:300])
        return {**out, "status": "deferred", "summary": "the product is starting; will retry"}
    budget = float(body.get("budget_s") or os.environ.get("KERNEL_BUDGET_S", "30"))
    if any(w.get("type") == kind for w in k.mold.webhooks):
        event = payload if isinstance(payload, dict) and "data" in payload else \
            {"type": kind, "data": payload}
        msg_id = rid[6:] if rid.startswith("event:") else rid
        res = await k.webhook(msg_id, event)
        return {**out, "status": "handled", "summary": json.dumps(res)[:500]}
    now = _vnow(body.get("virtual_now")) or datetime.now(timezone.utc)
    res = await k.deliver(kind, payload, rid, now=now, budget_s=budget)
    return {**out, **res}
