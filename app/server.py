"""Internal HTTP endpoint the router calls: POST /deliver. STUB (no world actions)."""
from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI

VERSION = os.environ.get("APP_VERSION", "dev")
PRODUCT_ID = os.environ.get("APP_PRODUCT_ID", "dev")
IS_STUB = True  # the guard refuses mark_build_complete while this is True
TEST_HOOKS = os.environ.get("APP_TEST_HOOKS") == "1"

app = FastAPI()


@app.get("/health")
async def health():
    return {"ok": True, "version": VERSION, "product_id": PRODUCT_ID, "stub": IS_STUB}


@app.post("/deliver")
async def deliver(body: dict):
    if TEST_HOOKS:
        await asyncio.sleep(float((body.get("payload") or {}).get("_test_sleep_s", 0)))
    return {"request_id": body.get("request_id"), "status": "deferred",
            "served_by_version": VERSION,
            "summary": f"stub {VERSION}: received {body.get('kind')}, no action taken yet"}
