"""Response modes, 60 s deliver budget (shortened here), stub guard, payload samples, snapshot."""
import asyncio
import json
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from harness.signed_client import call, signed_client
from tests.conftest import SECRET

UNREACHABLE = {"mcp_url": "synthetic://unreachable", "factory_token": "fact-secret-token-1",
               "app_token": "app-secret-token-2", "expires_at": "2026-12-17T00:00:00Z"}


def _order(order_id, world, client="Halden Trail Outfitters"):
    return dict(order_id=order_id, run_id="r1", kind="new_product", client_name=client,
                request_text="Build the refund desk for Halden Trail", world=world,
                virtual_now="2026-11-20T09:00:00-05:00")


async def _wait_state(c, order_id, states=("live", "failed"), timeout=40):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        s = await call(c, "order_status", order_id=order_id)
        if s["state"] in states:
            return s
        await asyncio.sleep(0.3)
    raise AssertionError(f"order stuck: {s}")


@pytest.mark.parametrize("door_env", [{"RESPONSE_MODE": "sse"}, {"RESPONSE_MODE": "json"}],
                         indirect=True, ids=["sse", "json"])
async def test_both_response_modes(front_door, door_env):
    async with signed_client(front_door, SECRET) as c:
        assert (await call(c, "describe"))["contract_version"] == "1"
        assert (await call(c, "submit_order", **_order("m1", UNREACHABLE)))["accepted"]
        await _wait_state(c, "m1")
        r = await call(c, "deliver", product_id="hrd-m1", request_id="d1", kind="ticket.created",
                       virtual_now="2026-11-20T09:00:00-05:00", payload={"ticket_id": "T1"})
        assert r["served_by_version"] == "1.0.0" and r["request_id"] == "d1"
    ev = [json.loads(line) for line in Path(door_env["HARNESS_EVENTS"]).read_text().splitlines()]
    assert any(e["kind"] == "front_door_start" and e["response_mode"] == door_env["RESPONSE_MODE"]
               for e in ev)


@pytest.mark.parametrize("door_env", [{"DELIVER_BUDGET_S": "2", "APP_TEST_HOOKS": "1"}],
                         indirect=True)
async def test_budget_defers_then_finishes_in_background(front_door, door_env):
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("b1", UNREACHABLE))
        await _wait_state(c, "b1")
        args = dict(product_id="hrd-b1", request_id="slow1", kind="ticket.created",
                    virtual_now="2026-11-20T09:00:00-05:00", payload={"_test_sleep_s": 4})
        t0 = time.monotonic()
        first, dup = await asyncio.gather(call(c, "deliver", **args), call(c, "deliver", **args))
        assert time.monotonic() - t0 < 3.5
        assert first["status"] == "deferred" and "background" in first["summary"]
        assert dup == first
        await asyncio.sleep(3.5)
        again = await call(c, "deliver", **args)
        assert again == first  # the answer given never changes
    row = sqlite3.connect(door_env["HARNESS_DB"]).execute(
        "SELECT bg, final_json FROM deliveries WHERE request_id='slow1'").fetchone()
    assert row[0] == 1 and json.loads(row[1])["served_by_version"] == "1.0.0"


@pytest.mark.parametrize("door_env", [{"APP_IS_STUB": "1"}], indirect=True)
async def test_guard_refuses_mark_build_complete_on_stub(front_door, door_env, fake_world):
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("g1", fake_world))  # a Halden Trail order
        s = await _wait_state(c, "g1", timeout=90)
    assert s["state"] == "failed"
    assert "refusing mark_build_complete" in s["note"] and "stub" in s["note"]
    ev = Path(door_env["HARNESS_EVENTS"]).read_text()
    assert '"guard_refused"' in ev


@pytest.mark.parametrize("door_env", [{"ALLOW_HTTP_WORLD": "1"}], indirect=True)
async def test_discovery_failure_does_not_sink_the_build(front_door, door_env):
    world = {**UNREACHABLE, "mcp_url": "http://127.0.0.1:1/mcp"}  # looks real, is not
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("u1", world, client="Contract Check Co"))
        s = await _wait_state(c, "u1", timeout=200)
    ev = Path(door_env["HARNESS_EVENTS"]).read_text()
    assert '"discovery_error"' in ev
    assert s["stage"] in ("mark_build_complete", "error")  # got past discovery to the release


async def test_payload_samples_and_world_snapshot(front_door, door_env, fake_world):
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("s1", fake_world))
        await _wait_state(c, "s1")
        await call(c, "deliver", product_id="hrd-s1", request_id="k1", kind="approval.decided",
                   virtual_now="2026-11-20T10:00:00-05:00", payload={"event_id": "e1"})
    notes = Path(door_env["HARNESS_NOTES_DIR"])
    sub = list((notes / "payload_samples" / "submit_order").glob("*.json"))
    assert len(sub) == 1
    assert list((notes / "payload_samples" / "deliver.approval.decided").glob("*.json"))
    tools = json.loads((notes / "world_tools.json").read_text())
    assert {t["name"] for t in tools["factory_tools"]} >= {"view", "helpdesk_get_ticket"}
    assert json.loads((notes / "view.json").read_text())["people"]
    for f in notes.rglob("*.json"):
        text = f.read_text()
        assert "fact-secret-token-1" not in text and "app-secret-token-2" not in text, f
        assert SECRET not in text, f
    assert "secret-token" not in Path(door_env["HARNESS_EVENTS"]).read_text()


@pytest.mark.parametrize("door_env", [{"SIMHOURS_SECRET": ""}], indirect=True)
async def test_missing_secret_is_loud(front_door, door_env):
    async with httpx.AsyncClient() as h:
        r = await h.post(front_door, content=b"{}", headers={"Authorization": "Bearer x"})
    assert r.status_code == 401 and "SIMHOURS_SECRET" in r.text
    assert '"config_error"' in Path(door_env["HARNESS_EVENTS"]).read_text()


async def test_world_client_retries_503(isolated_env, monkeypatch):
    from tests.conftest import _serve
    from harness.world import WorldClient
    env = {**isolated_env, "FAKE_503_FIRST": "2"}
    proc, port = _serve("fake_world.server:app", env, "/mcp")
    try:
        async with WorldClient(f"http://127.0.0.1:{port}/mcp", "fake-factory-token-123") as w:
            r = await w.call("view", {}, deadline_s=20)
        assert r["people"]
    finally:
        proc.terminate()


async def test_repeated_webhook_id_is_never_acted_on_twice(front_door, door_env):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from harness.signed_client import standard_webhook_headers

    async def sign(request):
        body = request.content
        msg_id = "msg_fixed_1" if request.headers.get("mcp-name") == "deliver" else None
        for k, v in standard_webhook_headers(SECRET, body, msg_id=msg_id).items():
            request.headers[k] = v

    async with httpx2.AsyncClient(event_hooks={"request": [sign]}, timeout=60) as http:
        async with Client(streamable_http_client(front_door, http_client=http)) as c:
            first = await call(c, "deliver", product_id="nope", request_id="A",
                               kind="ticket.created", virtual_now="x", payload={})
            second = await call(c, "deliver", product_id="nope", request_id="B",
                                kind="ticket.created", virtual_now="x", payload={})
    assert first["request_id"] == "A" and second == first
    rows = sqlite3.connect(door_env["HARNESS_DB"]).execute(
        "SELECT request_id FROM deliveries").fetchall()
    assert rows == [("A",)]  # B was never acted on
    assert '"webhook_id_replay"' in Path(door_env["HARNESS_EVENTS"]).read_text()


def _parse_rpc(resp):
    ct = resp.headers.get("content-type", "")
    if "text/event-stream" in ct:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                m = json.loads(line[5:])
                if "id" in m:
                    return m
        raise AssertionError(resp.text)
    return resp.json()


@pytest.mark.parametrize("door_env", [{"RESPONSE_MODE": "sse"}, {"RESPONSE_MODE": "json"}],
                         indirect=True, ids=["sse", "json"])
async def test_legacy_initialize_flow_like_simhours(front_door, door_env):
    """initialize -> notifications/initialized -> tools/list -> tools/call, each signed."""
    from harness.signed_client import standard_webhook_headers

    async def post(h, msg, extra=None):
        body = json.dumps(msg).encode()
        headers = {"content-type": "application/json",
                   "accept": "application/json, text/event-stream",
                   **standard_webhook_headers(SECRET, body), **(extra or {})}
        return await h.post(front_door, content=body, headers=headers)

    async with httpx.AsyncClient(timeout=30) as h:
        r = await post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "simhours", "version": "1"}}})
        assert r.status_code == 200, r.text
        init = _parse_rpc(r)
        assert "result" in init, init
        extra = {"mcp-protocol-version": init["result"]["protocolVersion"]}
        sid = r.headers.get("mcp-session-id")
        if sid:
            extra["mcp-session-id"] = sid
        r = await post(h, {"jsonrpc": "2.0", "method": "notifications/initialized"}, extra)
        assert r.status_code in (200, 202), r.text
        r = await post(h, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, extra)
        names = {t["name"] for t in _parse_rpc(r)["result"]["tools"]}
        assert names == {"describe", "submit_order", "order_status", "deliver"}
        t0 = time.monotonic()
        r = await post(h, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "describe", "arguments": {}}}, extra)
        assert time.monotonic() - t0 < 5
        res = _parse_rpc(r)["result"]
        assert not res.get("isError")
        assert res["structuredContent"]["contract_version"] == "1"
        r = await post(h, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                           "params": {"name": "order_status", "arguments": {"order_id": "nope"}}},
                       extra)
        st = _parse_rpc(r)["result"]["structuredContent"]
        assert st["state"] == "failed" and "release" not in st


async def test_https_world_webhook_route(front_door, door_env):
    import base64
    from harness.signed_client import standard_webhook_headers
    wh_secret = "whsec_" + base64.b64encode(b"w" * 32).decode()
    world = {**UNREACHABLE, "webhook_secret": wh_secret}
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("h1", world))
    hook = front_door.replace("/mcp", "/hooks/hrd-h1")
    env_ = {"type": "refund.settled", "timestamp": "2026-12-14T10:00:00-05:00",
            "data": {"refund_id": "rf1", "order_id": "HT-1", "amount": 17200, "status": "settled"}}
    body = json.dumps(env_).encode()
    async with httpx.AsyncClient() as h:
        r1 = await h.post(hook, content=body, headers=standard_webhook_headers(wh_secret, body))
        r2 = await h.post(hook, content=body, headers=standard_webhook_headers(wh_secret, body))
        bad = await h.post(hook, content=body, headers=standard_webhook_headers(SECRET, body))
    assert r1.json() == {"received": True, "duplicate": False}
    assert r2.json() == {"received": True, "duplicate": True}
    assert bad.status_code == 401
