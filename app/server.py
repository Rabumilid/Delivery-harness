"""Internal HTTP endpoint the router calls: POST /deliver. The Halden Trail refund desk."""
from __future__ import annotations

import os
import traceback

from fastapi import FastAPI, HTTPException

from app import execute
from harness import events

VERSION = os.environ.get("APP_VERSION", "dev")
PRODUCT_ID = os.environ.get("APP_PRODUCT_ID", "dev")
# The Halden guard refuses mark_build_complete while this is True. Phase 3 suite passed
# (16 Dec 15:35 UTC): this app is the real refund desk. APP_IS_STUB=1 brings the guard back.
IS_STUB = os.environ.get("APP_IS_STUB", "0") != "0"

TEST_HOOKS = os.environ.get("APP_TEST_HOOKS") == "1"

app = FastAPI()


@app.get("/health")
async def health():
    return {"ok": True, "version": VERSION, "product_id": PRODUCT_ID, "stub": IS_STUB}


@app.post("/deliver")
async def deliver(body: dict):
    kind = body.get("kind")
    payload = body.get("payload") or {}
    product = body.get("product_id") or PRODUCT_ID
    out = {"request_id": body.get("request_id"), "served_by_version": VERSION}
    if TEST_HOOKS and payload.get("_test_sleep_s"):  # tests only: simulate slow work
        import asyncio
        await asyncio.sleep(float(payload["_test_sleep_s"]))
        return {**out, "status": "handled", "summary": "test sleep done"}
    try:
        if kind == "ticket.created":
            res = await execute.handle_ticket(product, payload, body.get("virtual_now") or "")
        elif kind == "approval.decided":
            res = await execute.handle_approval(product, payload)
        elif kind == "refund.settled":
            res = execute.handle_settled(payload)
        elif isinstance(kind, str) and kind.startswith("schedule."):
            res = execute.handle_schedule(product, kind, payload)
        else:
            events.log("unknown_delivery_kind", kind_=kind, request_id=body.get("request_id"))
            res = {"status": "rejected", "summary": f"unsupported delivery kind {kind!r}"}
    except execute.UnknownApproval as e:
        raise HTTPException(409, f"unknown approval {e}; retry")  # webhook forwarder retries
    except Exception as e:
        events.log("app_error", kind_=kind, error=traceback.format_exc()[-1500:])
        res = {"status": "deferred", "summary": f"internal error, handed off: {type(e).__name__}"}
        raise HTTPException(500, res["summary"]) from e
    return {**out, **res}
