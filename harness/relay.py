"""Relay transport: connect OUT to Sim Hours and serve the Factory contract from its inbox.

Loop per poller: endpoint_inbox_next(wait_s=20) -> endpoint_inbox_ack -> handle -> endpoint_reply.
Item kinds: call (one of our 4 tools), health, probe, webhook (world -> app events).
A message_id seen before gets its first output again (never acted on twice).
Runs inside the front door process (same tool handlers, same store), started at startup when
SIMHOURS_RELAY_URL and SIMHOURS_RELAY_KEY are set.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import time
from typing import Any

from harness import config, events, samples, store, webhooks
from harness.world import WorldClient, WorldError

POLLERS = 3           # guide: max 4 concurrent polls (extra ones get relay_too_many_polls)
WAIT_S = 8            # guide: 0-25; short polls, staggered, so an item never waits long
MAX_OUTPUT = 60_000   # guide: output <= 64 KiB

STALL_S = WAIT_S + 75  # a poller with no progress for this long is replaced (live run 1: all hung 17 min)
WATCH_S = 15

_tasks: set[asyncio.Task] = set()
_beat: dict[int, float] = {}            # poller -> monotonic time of its last progress
_gen: dict[int, int] = {}               # poller -> generation; a replaced poller exits when it notices
_ptask: dict[int, asyncio.Task] = {}
_status: dict[str, Any] = {"connected": False, "last_poll": None, "items": 0, "errors": 0}


def status() -> dict[str, Any]:
    return dict(_status)


def _spawn(coro) -> asyncio.Task:
    t = asyncio.get_running_loop().create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


def _tools() -> dict[str, Any]:
    from harness import front_door
    return {"describe": front_door.describe, "submit_order": front_door.submit_order,
            "order_status": front_door.order_status, "deliver": front_door.deliver}


def _first(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return None


def call_parts(item: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """Tool name and arguments of a `call` item, whatever the nesting."""
    inner = _first(item, "call", "request", "params", "body", "payload") or {}
    if isinstance(inner, dict) and isinstance(inner.get("params"), dict):  # JSON-RPC shaped
        inner = inner["params"]
    tool = _first(item, "tool", "name", "tool_name") or _first(inner, "tool", "name", "tool_name")
    args = _first(item, "arguments", "args", "input") or _first(inner, "arguments", "args", "input")
    return tool, (args if isinstance(args, dict) else {})


def webhook_envelope(item: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """The {"type","timestamp","data"} envelope of a webhook item, and its webhook id."""
    for cand in (item, *(item.get(k) for k in ("args", "webhook", "body", "payload", "event",
                                               "envelope") if isinstance(item.get(k), dict)),
                 *(item["args"].get(k) for k in ("body", "payload", "event", "envelope", "webhook")
                   if isinstance(item.get("args"), dict) and isinstance(item["args"].get(k), dict))):
        if isinstance(cand, dict) and "type" in cand and "data" in cand:
            wid = _first(item, "webhook_id") or _first(cand, "webhook_id", "id")
            headers = item.get("headers") or {}
            if isinstance(headers, dict):
                wid = wid or headers.get("webhook-id")
            return cand, wid
        if isinstance(cand, dict) and isinstance(cand.get("body"), str):
            env = webhooks.parse_body(cand["body"].encode())
            if env and "type" in env:
                return env, _first(item, "webhook_id", "message_id")
    return None, None


async def handle(item: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Returns (output, error)."""
    kind = item.get("kind")
    tools = _tools()
    if kind in ("health", "probe"):
        return await tools["describe"](), None
    if kind == "call":
        tool, args = call_parts(item)
        fn = tools.get(tool or "")
        if fn is None:
            return None, {"code": "unknown_tool", "message": f"no tool {tool!r}"}
        params = inspect.signature(fn).parameters
        extra = sorted(set(args) - set(params))
        if extra:
            events.log("relay_extra_args", tool=tool, extra=extra)
        from harness import front_door
        front_door.transport.set("relay")  # this task's context only
        try:
            return await fn(**{k: v for k, v in args.items() if k in params}), None
        except TypeError as e:
            return None, {"code": "invalid_arguments", "message": str(e)[:500]}
    if kind == "webhook":
        env, wid = webhook_envelope(item)
        if env is None:
            return None, {"code": "bad_webhook", "message": "no {type,data} envelope found"}
        pid = webhooks.product_for(_first(item, "run_id") or _first(env, "run_id"),
                                   _first(item, "product_id"))
        return webhooks.receive(env, wid or item.get("message_id"), pid, "relay"), None
    return None, {"code": "unknown_kind", "message": f"unknown item kind {kind!r}"}


async def _process(w: WorldClient, item: dict[str, Any]) -> None:
    """Handle one item using the poller's warm reply connection."""
    try:
        await _process_with(w, item)
    except Exception as e:
        events.log("relay_process_error", message_id=item.get("message_id"), error=repr(e)[:500])


async def _ack(w: WorldClient, mid: str) -> None:
    try:
        await w.call("endpoint_inbox_ack", {"message_id": mid}, deadline_s=10)
    except WorldError as e:
        events.log("relay_ack_error", message_id=mid, error=e.message[:300])


async def _process_with(w: WorldClient, item: dict[str, Any]) -> None:
    mid = str(item.get("message_id"))
    t0 = time.monotonic()
    ack = asyncio.get_running_loop().create_task(_ack(w, mid))  # in parallel with the work
    _tasks.add(ack)
    ack.add_done_callback(_tasks.discard)
    try:
        samples.save_raw(f"relay.{item.get('kind')}", item)
    except Exception:
        pass
    key = f"relay:{mid}"
    state, stored = store.claim_message(key, item.get("kind"), call_parts(item)[0])
    if state == "pending":
        ack.cancel()
        return  # another poller is on it
    if state == "done" and stored and stored["rpc_json"]:
        reply = json.loads(stored["rpc_json"])  # re-offered item: same answer, no new action
        events.log("relay_replay", message_id=mid)
    else:
        try:
            out, err = await handle(item)
        except Exception as e:
            out, err = None, {"code": "internal_error", "message": repr(e)[:500]}
            events.log("relay_handler_error", message_id=mid, error=repr(e))
        reply = {"output": out} if err is None else {"error": err}
        if err is None and len(json.dumps(out, default=str)) > MAX_OUTPUT:
            reply = {"error": {"code": "output_too_large"}}
        if err is None or err.get("code") != "internal_error":
            store.finish_message(key, 200, reply)
        else:
            store.drop_message(key)
    # do not wait for the ack (it can take seconds): reply as soon as the output is ready
    try:
        r = await w.call("endpoint_reply", {"message_id": mid, **reply}, deadline_s=20)
    except WorldError as e:
        r = {"error": e.message[:300]}
    late_ms = int(time.time() * 1000) - int(item.get("deadline_ms") or 0) \
        if item.get("deadline_ms") else None
    events.log("relay_item", message_id=mid, item_kind=item.get("kind"),
               tool=call_parts(item)[0], run_id=item.get("run_id"), ok="output" in reply,
               reply_status=r, seconds=round(time.monotonic() - t0, 3),
               past_deadline_ms=late_ms if late_ms and late_ms > 0 else 0)


async def _poller(n: int, url: str, key: str, gen: int = 0) -> None:
    _beat[n] = time.monotonic()
    await asyncio.sleep(n * WAIT_S / POLLERS)  # stagger so polls overlap and restart often
    backoff = 1.0
    while _gen.get(n, 0) == gen:
        _beat[n] = time.monotonic()
        try:
            async with WorldClient(url, key, label=f"relay{n}") as w, \
                    WorldClient(url, key, label=f"relay{n}-reply") as rw:
                await rw.list_tools(deadline_s=20)  # warm the reply connection up front
                while _gen.get(n, 0) == gen:      # replaced by the watchdog: stop
                    _beat[n] = time.monotonic()
                    try:
                        res = await w.call("endpoint_inbox_next", {"wait_s": WAIT_S},
                                           deadline_s=WAIT_S + 30, attempt_timeout_s=WAIT_S + 15)
                    except WorldError as e:
                        if e.retryable:
                            raise  # transport trouble: reconnect
                        # a relay answer such as relay_too_many_polls: same connection, retry
                        _status["errors"] += 1
                        events.log("relay_poll_refused", poller=n, error=e.message[:300])
                        await asyncio.sleep(2 + n)
                        continue
                    _status.update(connected=True, last_poll=time.time())
                    backoff = 1.0
                    item = (res or {}).get("item") if isinstance(res, dict) else None
                    if item:
                        _status["items"] += 1
                        _spawn(_process(rw, item))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _status.update(errors=_status["errors"] + 1)
            events.log("relay_poller_error", poller=n, error=repr(e)[:500])
            events.log("relay_reconnect", poller=n, backoff_s=backoff, level="WARNING")
            _beat[n] = time.monotonic() + backoff
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


def _replace(n: int, url: str, key: str) -> None:
    _gen[n] = _gen.get(n, 0) + 1
    old = _ptask.get(n)
    if old is not None and not old.done():
        old.cancel()                      # never awaited: a teardown stuck in the transport must not block
    _ptask[n] = _spawn(_poller(n, url, key, _gen[n]))


async def _watchdog(url: str, key: str) -> None:
    """A poller stuck anywhere (connect, poll, teardown) stops making progress; replace it. The
    replaced one exits on its next loop if it ever wakes up, so the poll count stays bounded."""
    while True:
        await asyncio.sleep(WATCH_S)
        now = time.monotonic()
        for n in range(POLLERS):
            idle = now - _beat.get(n, now)
            if idle > STALL_S:
                _status["errors"] += 1
                events.log("relay_poller_stalled", poller=n, idle_s=round(idle, 1), level="WARNING")
                _replace(n, url, key)


def start() -> bool:
    url, key = config.relay_settings()
    if not (url and key):
        return False
    for n in range(POLLERS):
        _replace(n, url, key)
    _spawn(_watchdog(url, key))
    events.log("relay_started", url=url, pollers=POLLERS)
    return True


def stop() -> None:
    for t in list(_tasks):
        t.cancel()
    _ptask.clear()
    _beat.clear()
    _status["connected"] = False
