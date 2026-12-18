"""Relay transport against a fake relay (names and inputs from the Factory contract v1 guide)."""
import asyncio
import json
import sqlite3
import time

import httpx
import pytest

from tests.conftest import _serve

pytestmark = pytest.mark.slow  # real relay timing: unacked return, poll collisions

KEY = "swrelay.v1.fake-key"


@pytest.fixture
def relay_and_door(isolated_env, request):
    renv = {**isolated_env, "FAKE_RELAY_KEY": KEY, **(getattr(request, "param", None) or {})}
    rproc, rport = _serve("fake_world.relay:app", renv, "/admin/replies")
    env = {**isolated_env, "SIMHOURS_RELAY_URL": f"http://127.0.0.1:{rport}/mcp",
           "SIMHOURS_RELAY_KEY": KEY, "SIMHOURS_SECRET": ""}
    dproc, dport = _serve("harness.front_door:app", env)
    yield f"http://127.0.0.1:{rport}", env
    dproc.terminate()
    try:
        dproc.wait(8)
    except Exception:
        dproc.kill()
        raise AssertionError("front door did not stop on SIGTERM")
    rproc.kill()  # fake relay would otherwise wait out an open 20 s long-poll
    rproc.wait(5)
    try:
        for (pid,) in sqlite3.connect(env["HARNESS_DB"]).execute("SELECT pid FROM versions"):
            import os
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
    except Exception:
        pass


async def _enqueue(base, item):
    async with httpx.AsyncClient() as h:
        await h.post(f"{base}/admin/enqueue", json=item)


async def _replies(base, n, timeout=30):
    t0 = time.monotonic()
    async with httpx.AsyncClient() as h:
        while time.monotonic() - t0 < timeout:
            r = (await h.get(f"{base}/admin/replies")).json()
            if len(r["replies"]) >= n:
                return r
            await asyncio.sleep(0.2)
    raise AssertionError(f"only {r}")


async def test_relay_health_and_calls(relay_and_door):
    base, env = relay_and_door
    # real item shape seen from Sim Hours (16 Dec): tool + args, deadline_ms
    await _enqueue(base, {"message_id": "m1", "run_id": None, "kind": "health",
                          "sent_at": "x", "deadline": "x",
                          "deadline_ms": int(time.time() * 1000) + 5000, "delivery": 1,
                          "tool": "describe", "args": {}})
    t0 = time.monotonic()
    r = await _replies(base, 1)
    assert time.monotonic() - t0 < 3
    assert r["replies"][0]["output"]["contract_version"] == "1"
    for _ in range(30):  # the ack runs alongside the reply; it may land just after it
        if "m1" in r["acks"]:
            break
        await asyncio.sleep(0.1)
        async with httpx.AsyncClient() as h:
            r = (await h.get(f"{base}/admin/replies")).json()
    assert "m1" in r["acks"]
    await asyncio.sleep(0.3)
    ev = [json.loads(x) for x in open(env["HARNESS_EVENTS"])]
    it = [e for e in ev if e["kind"] == "relay_item"]
    assert it and it[0]["item_kind"] == "health" and it[0]["past_deadline_ms"] == 0

    await _enqueue(base, {"message_id": "m2", "kind": "call", "tool": "deliver",
                          "args": {"product_id": "nope", "request_id": "R1",
                                        "kind": "ticket.created", "virtual_now": "x",
                                        "payload": {"ticket_id": "T1", "order_id": ""}}})
    r = await _replies(base, 2)
    out = r["replies"][1]["output"]
    assert out["status"] == "rejected" and out["request_id"] == "R1"

    # same message_id re-offered (e.g. not acked in 30 s): same output, not acted on again
    await _enqueue(base, {"message_id": "m2", "kind": "call", "tool": "deliver",
                          "arguments": {"product_id": "nope", "request_id": "R2",
                                        "kind": "ticket.created", "virtual_now": "x",
                                        "payload": {}}})
    r = await _replies(base, 3)
    assert r["replies"][2]["output"] == out
    rows = sqlite3.connect(env["HARNESS_DB"]).execute("SELECT request_id FROM deliveries").fetchall()
    assert rows == [("R1",)]

    await _enqueue(base, {"message_id": "m3", "kind": "call", "tool": "nope", "arguments": {}})
    r = await _replies(base, 4)
    assert r["replies"][3]["error"]["code"] == "unknown_tool"


async def test_relay_submit_order_and_status(relay_and_door):
    base, env = relay_and_door
    world = {"mcp_url": "https://synthetic.invalid/api/mcp/runs/r1", "factory_token": "t1-xxxxxx",
             "app_token": "t2-xxxxxx", "webhook_secret": "whsec_x", "expires_at": "x"}
    args = dict(order_id="o1", run_id="r1", kind="new_product", client_name="Contract Check",
                request_text="x", world=world, virtual_now="2026-12-13T18:00:00-05:00")
    await _enqueue(base, {"message_id": "s1", "kind": "call", "tool": "submit_order",
                          "arguments": args})
    r = await _replies(base, 1)
    assert r["replies"][0]["output"]["accepted"] is True
    await asyncio.sleep(1)
    await _enqueue(base, {"message_id": "s2", "kind": "call", "tool": "order_status",
                          "arguments": {"order_id": "o1"}})
    r = await _replies(base, 2)
    st = r["replies"][1]["output"]
    assert st["state"] in {"queued", "discovering", "building", "testing", "deploying", "live",
                           "failed"}
    assert not isinstance(st.get("release"), dict)


async def test_relay_webhook_dedup(relay_and_door):
    base, env = relay_and_door
    env_ = {"type": "approval.decided", "timestamp": "2026-12-14T09:00:00-05:00",
            "data": {"approval_id": "A1", "subject": "x", "amount": 41200,
                     "decision": "approved", "by": "tomas"}}
    await _enqueue(base, {"message_id": "w1", "kind": "webhook", "webhook_id": "wh1",
                          "body": env_})
    await _enqueue(base, {"message_id": "w2", "kind": "webhook", "webhook_id": "wh2",
                          "body": env_})  # same event, new webhook id
    r = await _replies(base, 2)
    outs = sorted(json.dumps(x["output"]) for x in r["replies"])
    assert '"duplicate": true' in outs[0] or '"duplicate": true' in outs[1]
    n = sqlite3.connect(env["HARNESS_DB"]).execute("SELECT count(*) FROM world_events").fetchone()
    assert n == (1,)


@pytest.mark.parametrize("relay_and_door", [{"FAKE_MAX_POLLS": "1"}], indirect=True)
async def test_pollers_survive_too_many_polls(relay_and_door):
    base, env = relay_and_door
    await asyncio.sleep(12)  # pollers collide on the 1-poll limit and keep retrying
    for i in range(4):
        t0 = time.monotonic()
        await _enqueue(base, {"message_id": f"p{i}", "kind": "health", "tool": "describe",
                              "args": {}})
        r = await _replies(base, i + 1, timeout=15)
        assert time.monotonic() - t0 < 10
    assert r["refused"] > 0
    ev = open(env["HARNESS_EVENTS"]).read()
    assert '"relay_poll_refused"' in ev


async def test_relay_webhook_under_args(relay_and_door):
    base, env = relay_and_door
    env_ = {"type": "refund.settled", "timestamp": "2026-12-14T10:00:00-05:00",
            "data": {"refund_id": "rf9", "order_id": "HT-1", "amount": 17200, "status": "settled"}}
    await _enqueue(base, {"message_id": "w9", "run_id": "run-x", "kind": "webhook",
                          "delivery": 1, "args": {"webhook_id": "wh9", "body": env_}})
    r = await _replies(base, 1)
    assert r["replies"][0]["output"]["received"] is True
