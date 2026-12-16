"""Internal HTTP endpoint the router calls: POST /deliver. Phase 1 stub."""
from __future__ import annotations

import os

from fastapi import FastAPI

VERSION = os.environ.get("APP_VERSION", "dev")
PRODUCT_ID = os.environ.get("APP_PRODUCT_ID", "dev")

app = FastAPI()


@app.get("/health")
async def health():
    return {"ok": True, "version": VERSION, "product_id": PRODUCT_ID}


@app.post("/deliver")
async def deliver(body: dict):
    return {"request_id": body.get("request_id"), "status": "deferred",
            "served_by_version": VERSION,
            "summary": f"stub {VERSION}: received {body.get('kind')}, no action taken yet"}
