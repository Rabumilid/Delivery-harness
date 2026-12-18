"""Local contract check through the relay code path (harness.relay.handle) with fake inbox items.

Covers what the Sim Hours contract check probes: describe/health answer fast while a slow build
runs, every deliver answer fits the output schema on every path, submit_order is idempotent, a
change order is accepted, order_status has the contract shape. No network, no real world."""
import asyncio
import time

import pytest

SCHEMA_KEYS = {"request_id", "status", "served_by_version", "summary"}


def fits(out, rid):
    assert isinstance(out, dict) and set(out) <= SCHEMA_KEYS, out
    assert out["request_id"] == rid and out["status"] in ("handled", "deferred", "rejected"), out
    for k in ("served_by_version", "summary"):
        if k in out:
            assert isinstance(out[k], str) and out[k] != "", out
    assert len(out.get("summary", "")) <= 2000
    return out


@pytest.fixture
def door(isolated_env, monkeypatch):
    from harness import config, front_door, orders, relay
    from harness.factory import run as factory_run
    monkeypatch.setenv("FACTORY_MODE", "1")
    calls = {"factory": [], "minimal": []}

    async def slow_factory(order_id):          # a model-driven build would be slow
        calls["factory"].append(order_id)
        await asyncio.sleep(30)

    async def minimal(order_id):
        calls["minimal"].append(order_id)
    monkeypatch.setattr(factory_run, "run_order", slow_factory)
    monkeypatch.setattr(orders, "run", minimal)
    monkeypatch.setattr(config, "DELIVER_BUDGET_S", 0.5)
    monkeypatch.setattr(config, "BACKGROUND_WORK_S", 0.5)
    monkeypatch.setattr(config, "RUN_LOCK", config.VAR_DIR / "run-active.lock")   # never the real lock
    front_door._DESCRIBE = None
    return relay, front_door, calls


def call(tool, **args):
    if tool == "submit_order":
        args.setdefault("virtual_now", "2026-01-05T08:00:00+00:00")
    return {"kind": "call", "message_id": f"m-{tool}-{time.monotonic_ns()}", "tool": tool, "args": args}


SYNTH = {"mcp_url": "http://example.invalid/mcp", "factory_token": "t"}     # contract-check world
REAL = {"mcp_url": "https://world.example/mcp", "factory_token": "t"}


async def test_describe_fast_while_a_slow_build_runs(door):
    relay, fd, calls = door
    out, err = await relay.handle(call("submit_order", order_id="o-real", run_id="r1", kind="new_product",
                                       client_name="C", request_text="x", world=REAL))
    assert err is None and out["accepted"] is True
    blocker = asyncio.create_task(asyncio.to_thread(time.sleep, 2))      # blocking work, off the loop
    t0 = time.monotonic()
    for item in ({"kind": "health", "message_id": "h1"}, call("describe"), call("order_status", order_id="o-real")):
        out, err = await relay.handle(item)
        assert err is None
    assert time.monotonic() - t0 < 1.0
    assert out["state"] and "stage" in out
    blocker.cancel()


async def test_contract_check_order_never_starts_a_model_build(door):
    relay, fd, calls = door
    out, _ = await relay.handle(call("submit_order", order_id="check-1", run_id="r", kind="new_product",
                                     client_name="C", request_text="x", world=SYNTH))
    await asyncio.sleep(0.05)
    assert out["accepted"] is True and calls["minimal"] == ["check-1"] and calls["factory"] == []


async def test_submit_order_idempotent_and_change_accepted(door):
    relay, fd, calls = door
    a, _ = await relay.handle(call("submit_order", order_id="o1", run_id="r", kind="new_product",
                                   client_name="C", request_text="x", world=SYNTH))
    b, _ = await relay.handle(call("submit_order", order_id="o1", run_id="r", kind="new_product",
                                   client_name="C", request_text="x", world=SYNTH))
    await asyncio.sleep(0.05)
    assert a["product_id"] == b["product_id"] and calls["minimal"] == ["o1"]
    c, err = await relay.handle(call("submit_order", order_id="o1-change", run_id="r", kind="change",
                                     client_name="C", request_text="raise the limit", world=SYNTH,
                                     product_id=a["product_id"]))
    assert err is None and c["accepted"] is True
    st, _ = await relay.handle(call("order_status", order_id="o1"))
    assert set(st) <= {"state", "stage", "note", "release"} and isinstance(st["state"], str)
    unknown, _ = await relay.handle(call("order_status", order_id="nope"))
    assert unknown["state"] == "failed"


async def test_deliver_fits_the_schema_on_every_path(door, monkeypatch):
    relay, fd, calls = door
    from harness import router, store

    def d(rid, pid="p1"):
        return call("deliver", product_id=pid, request_id=rid, kind="k", virtual_now="2026-01-01T00:00:00Z",
                    payload={"x": 1})
    # unknown product / no live version
    out, err = await relay.handle(d("r-unknown", "nobody"))
    assert err is None and fits(out, "r-unknown")["status"] == "rejected" and "served_by_version" not in out
    # duplicate: the same answer again, still on schema
    again, _ = await relay.handle(d("r-unknown", "nobody"))
    assert fits(again, "r-unknown") == out
    route = {"product_id": "p1", "version": "1.2.0", "port": 1}
    monkeypatch.setattr(router, "get", lambda pid: route if pid == "p1" else None)

    # app answers with extra fields and nulls: trimmed to the schema
    async def ok(route, body, timeout=0):
        return {"status": "handled", "summary": "done", "served_by_version": "1.2.0", "extra": 1, "debug": None}
    monkeypatch.setattr(router, "forward", ok)
    out, _ = await relay.handle(d("r-ok"))
    assert fits(out, "r-ok") == {"request_id": "r-ok", "status": "handled", "summary": "done",
                                 "served_by_version": "1.2.0"}

    # app answers off-schema (unknown status, null summary): rejected with a summary.
    # ("failed" is different: the door treats it as unfinished work and answers deferred.)
    async def odd(route, body, timeout=0):
        return {"status": "done-ish", "summary": None, "error": "boom"}
    monkeypatch.setattr(router, "forward", odd)
    out, _ = await relay.handle(d("r-odd"))
    assert fits(out, "r-odd")["status"] == "rejected" and out["summary"]

    # app error / timeout: deferred inside the budget, with the version
    async def broken(route, body, timeout=0):
        raise ConnectionError("app down")
    monkeypatch.setattr(router, "forward", broken)
    out, _ = await relay.handle(d("r-err"))
    assert fits(out, "r-err")["status"] == "deferred" and out["served_by_version"] == "1.2.0"

    # an exception inside the door: rejected, never a tool error
    def explode(*a, **k):
        raise RuntimeError("db locked")
    monkeypatch.setattr(store, "claim_delivery", explode)
    out, err = await relay.handle(d("r-exc"))
    assert err is None and fits(out, "r-exc")["status"] == "rejected"


def test_deliver_out_unit():
    from harness.front_door import deliver_out
    assert deliver_out(None, "a") == {"request_id": "a", "status": "rejected",
                                      "summary": "could not complete this request"}
    assert deliver_out({"status": "deferred", "served_by_version": None, "summary": "x" * 3000}, "b") == \
        {"request_id": "b", "status": "deferred", "summary": "x" * 2000}
