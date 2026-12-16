"""Order pipeline end to end against the fake world (factory tool names from the guide)."""
import asyncio
import json
import re
import time
from pathlib import Path

import httpx
import pytest

from harness.signed_client import call, signed_client
from tests.conftest import SECRET


async def _wait(c, order_id, states=("live", "failed"), timeout=60):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        s = await call(c, "order_status", order_id=order_id)
        if s["state"] in states:
            return s
        await asyncio.sleep(0.3)
    raise AssertionError(f"stuck: {s}")


async def _calls(world):
    async with httpx.AsyncClient() as h:
        return (await h.get(world["mcp_url"].replace("/mcp", "/admin/calls"))).json()


def _order(oid, world, client, kind="new_product", product_id=None):
    a = dict(order_id=oid, run_id="run-1", kind=kind, client_name=client,
             request_text="please build it", world=world,
             virtual_now="2026-12-13T18:00:00-05:00")
    if product_id:
        a["product_id"] = product_id
    return a


async def test_contract_check_order_then_change(front_door, door_env, fake_world):
    async with signed_client(front_door, SECRET) as c:
        acc = await call(c, "submit_order", **_order("cc-1", fake_world, "Contract Check Co"))
        pid = acc["product_id"]
        st = await _wait(c, "cc-1")
        assert st["state"] == "live" and st["release"] == "1.0.0", st
        calls = (await _calls(fake_world))["calls"]
        tools = [x["tool"] for x in calls]
        assert "view" in tools and tools.count("ask_person") == 4
        assert "policy_list" in tools and "policy_read" in tools
        mbc = [x for x in calls if x["tool"] == "mark_build_complete"]
        assert len(mbc) == 1
        rel = mbc[0]["release"]
        assert rel["product_id"] == pid and rel["version"] == "1.0.0"
        assert re.fullmatch(r"[0-9a-f]{7,64}", rel["commit_sha"])
        assert "webhook_url" not in rel  # no PUBLIC_URL configured
        conv = Path(door_env["HARNESS_CONVERSATIONS_DIR"]) / "cc-1.jsonl"
        assert len(conv.read_text().splitlines()) == 4

        r1 = await call(c, "deliver", product_id=pid, request_id="d1", kind="ticket.created",
                        virtual_now="2026-12-14T09:00:00-05:00", payload={"ticket_id": "T1"})
        assert r1["served_by_version"] == "1.0.0"

        await call(c, "submit_order", **_order("cc-1-change", fake_world, "Contract Check Co",
                                               kind="change", product_id=pid))
        st = await _wait(c, "cc-1-change")
        assert st["state"] == "live" and st["release"] == "1.1.0", st
        calls = (await _calls(fake_world))["calls"]
        rcl = [x for x in calls if x["tool"] == "report_change_live"]
        assert len(rcl) == 1 and rcl[0]["order_id"] == "cc-1-change"
        assert rcl[0]["version"] == "1.1.0"
        r2 = await call(c, "deliver", product_id=pid, request_id="d2", kind="ticket.created",
                        virtual_now="2026-12-14T10:00:00-05:00", payload={"ticket_id": "T2"})
        assert r2["served_by_version"] == "1.1.0"
        assert (await call(c, "deliver", product_id=pid, request_id="d1", kind="ticket.created",
                           virtual_now="x", payload={}))["served_by_version"] == "1.0.0"
    ev = Path(door_env["HARNESS_EVENTS"]).read_text()
    assert '"route_switch"' in ev and '"report_change_live"' in ev


@pytest.mark.parametrize("door_env", [{"APP_IS_STUB": "1"}], indirect=True)
async def test_halden_order_discovers_then_guard_refuses_stub(front_door, door_env, fake_world):
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("ht-1", fake_world, "Halden Trail"))
        st = await _wait(c, "ht-1", timeout=90)
    assert st["state"] == "failed" and "stub" in st["note"]
    calls = (await _calls(fake_world))["calls"]
    asks = [x for x in calls if x["tool"] == "ask_person"]
    assert 5 <= len(asks) <= 30  # repeat answers stop a person early
    assert asks[0]["persona_id"] == "p-tomas"  # Tomas first (run 1 lesson)
    assert all(len(a["question"]) <= 500 for a in asks)
    assert {a["persona_id"] for a in asks} == {"p-rosa", "p-tomas", "p-ivy", "p-sam"}
    assert not [x for x in calls if x["tool"] == "mark_build_complete"]


async def test_synthetic_world_makes_no_world_calls(front_door, door_env):
    world = {"mcp_url": "synthetic://check", "factory_token": "f-xxxxxxx", "app_token": "a-xxxxxx",
             "expires_at": "x"}
    async with signed_client(front_door, SECRET) as c:
        await call(c, "submit_order", **_order("syn-1", world, "Contract Check Co"))
        st = await _wait(c, "syn-1")
    assert st["state"] == "live" and "synthetic" in st["note"]
