"""MCP client to the world (world.mcp_url + a token).

Retries transient failures (HTTP 5xx/429, connection errors, tool results that say 503) with
jittered backoff inside a deadline, resending the *same* arguments, so the same idempotency_key.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections import deque
from contextlib import AsyncExitStack
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from harness import config, events

_TRANSIENT_TEXT = re.compile(r"\b(503|429)\b|service unavailable|temporarily unavailable|"
                             r"try again|rate limit", re.I)


class WorldError(Exception):
    def __init__(self, tool: str, message: str, retryable: bool = False):
        super().__init__(f"{tool}: {message}")
        self.tool, self.message, self.retryable = tool, message, retryable


def _result_payload(r: Any) -> Any:
    if r.structured_content is not None:
        sc = r.structured_content
        return sc["result"] if isinstance(sc, dict) and set(sc) == {"result"} else sc
    texts = [c.text for c in r.content if getattr(c, "type", None) == "text"]
    joined = "\n".join(texts)
    try:
        return json.loads(joined)
    except Exception:
        return joined


class WorldClient:
    """Use as `async with WorldClient(url, token) as w: await w.call("view", {})`."""

    def __init__(self, mcp_url: str, token: str, label: str = "world"):
        self.mcp_url, self.token, self.label = mcp_url, token, label
        self._stack: AsyncExitStack | None = None
        self._client: Client | None = None
        self._statuses: deque[int] = deque(maxlen=20)
        self.tools: dict[str, dict[str, Any]] = {}

    async def __aenter__(self) -> "WorldClient":
        return self  # connect lazily, inside the retry loop

    async def __aexit__(self, *exc) -> None:
        await self._close()

    async def _open(self) -> None:
        async def on_response(resp: httpx2.Response) -> None:
            self._statuses.append(resp.status_code)

        self._stack = AsyncExitStack()
        try:
            http = await self._stack.enter_async_context(httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {self.token}"},
                event_hooks={"response": [on_response]},
                timeout=httpx2.Timeout(20, read=60)))
            self._client = await self._stack.enter_async_context(
                Client(streamable_http_client(self.mcp_url, http_client=http)))
        except BaseException:
            await self._close()
            raise

    async def _close(self) -> None:
        stack, self._stack, self._client = self._stack, None, None
        if stack:
            try:
                async with asyncio.timeout(5):  # a stuck teardown must never hang the caller
                    await stack.aclose()
            except Exception:
                events.log("world_close_slow", world=self.label)

    async def list_tools(self, deadline_s: float = 30.0) -> list[dict[str, Any]]:
        async def op():
            res = await self._client.list_tools()  # type: ignore[union-attr]
            return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in res.tools]
        out = await self._retrying("tools/list", {}, op, deadline_s, 20.0)
        self.tools = {t["name"]: t for t in out}
        return out

    async def arg_names(self, tool: str) -> tuple[list[str], list[str]]:
        """(required, all) argument names of a tool, from the world's own tools/list."""
        if not self.tools:
            await self.list_tools()
        schema = (self.tools.get(tool) or {}).get("inputSchema") or {}
        props = list((schema.get("properties") or {}).keys())
        return list(schema.get("required") or []), props

    async def call(self, tool: str, args: dict[str, Any] | None = None, *,
                   deadline_s: float = 60.0, attempt_timeout_s: float = 30.0) -> Any:
        """Call a tool; retry transient failures until deadline_s with the SAME args
        (so the same idempotency_key). Raises WorldError."""
        args = args or {}

        async def op():
            r = await self._client.call_tool(tool, args)  # type: ignore[union-attr]
            payload = _result_payload(r)
            if r.is_error:
                try:  # run_ended (with the grade) can arrive as an MCP error result too
                    parsed = json.loads(payload) if isinstance(payload, str) else payload
                    if isinstance(parsed, dict) and "ok" in parsed:
                        unwrap_envelope(tool, parsed)
                except (ValueError, TypeError):
                    pass
                text = payload if isinstance(payload, str) else json.dumps(payload)
                raise WorldError(tool, text[:1000], retryable=bool(_TRANSIENT_TEXT.search(text)))
            return unwrap_envelope(tool, payload)
        return await self._retrying(tool, args, op, deadline_s, attempt_timeout_s)

    async def _retrying(self, tool: str, args: dict[str, Any], op, deadline_s: float,
                        attempt_timeout_s: float) -> Any:
        t_end = time.monotonic() + deadline_s
        attempt, delay = 0, 0.5
        while True:
            attempt += 1
            self._statuses.clear()
            t0 = time.monotonic()
            err: WorldError
            try:
                left = max(1.0, min(attempt_timeout_s, t_end - time.monotonic()))
                async with asyncio.timeout(left):
                    if self._client is None:
                        await self._open()
                    result = await op()
                events.log("world_call", world=self.label, tool=tool, args=args,
                           attempt=attempt, ok=True, seconds=round(time.monotonic() - t0, 3))
                return result
            except WorldError as e:
                err = e
            except Exception as e:  # transport / protocol / timeout / connect
                transient = (not self._statuses or any(s >= 500 or s == 429 for s in self._statuses)
                             or isinstance(e, (TimeoutError, httpx2.TransportError)))
                err = WorldError(tool, f"{type(e).__name__}: {e} statuses={list(self._statuses)}",
                                 retryable=transient)
                await self._close()
            events.log("world_call", world=self.label, tool=tool, args=args, attempt=attempt,
                       ok=False, retryable=err.retryable, error=err.message[:500],
                       seconds=round(time.monotonic() - t0, 3))
            if not err.retryable or time.monotonic() + delay >= t_end:
                raise err
            await asyncio.sleep(delay * (0.5 + random.random()))
            delay = min(delay * 2, 8.0)


def unwrap_envelope(tool: str, payload: Any) -> Any:
    """Sim Hours worlds answer {ok, data: {status, replayed, response, tool}, error, grade}.
    ok=false -> WorldError; ok=true -> data["response"] when present, else data."""
    if not (isinstance(payload, dict) and isinstance(payload.get("ok"), bool)
            and ("data" in payload or "error" in payload)):     # extra envelope fields (e.g. "scoring") allowed
        return payload
    if payload.get("grade"):
        events.log("world_grade", tool=tool, grade=payload["grade"])
        (config.NOTES_DIR / "last_grade.json").write_text(json.dumps(payload["grade"], indent=2))
    if payload.get("ok") is False and "run_ended" in json.dumps(payload.get("error")):
        config.run_lock_clear()
        events.log("run_ended", tool=tool)
    if payload.get("ok") is False:
        text = json.dumps(payload, default=str)
        raise WorldError(tool, text[:1000], retryable=bool(_TRANSIENT_TEXT.search(text)))
    data = payload.get("data")
    if isinstance(data, dict) and "response" in data and set(data) <= {"status", "replayed", "response", "tool"}:
        return data["response"]
    return data


# ------------------------------------------------------------------ read-only snapshot

def scrub(obj: Any, secrets: list[str]) -> Any:
    """Remove token values anywhere in a JSON-able object, plus token-named keys."""
    text = json.dumps(events.redact(obj), default=str)
    for s in secrets:
        if s and len(s) >= 6:
            text = text.replace(s, "***")
    return json.loads(text)


def _required_args(tool: dict[str, Any]) -> list[str]:
    return list((tool.get("inputSchema") or {}).get("required") or [])


async def snapshot(order_id: str, world: dict[str, Any]) -> dict[str, Any]:
    """Read-only: tools/list (factory and app token) and `view`. Writes notes/world_tools.json,
    notes/view.json and a per-order copy under notes/worlds/<order_id>/."""
    url = world.get("mcp_url")
    secrets = [str(world.get(k) or "") for k in ("factory_token", "app_token")]
    out: dict[str, Any] = {"order_id": order_id, "mcp_url": url, "taken_at": time.time()}
    if not config.world_url_ok(url) or not any(secrets):
        events.log("world_snapshot_skipped", order_id=order_id,
                   reason="mcp_url not https (synthetic during Check contract) or no token")
        return out
    view: Any = None
    for label, token_key in (("factory", "factory_token"), ("app", "app_token")):
        token = world.get(token_key)
        if not token:
            continue
        try:
            async with WorldClient(url, token, label=f"{order_id}:{label}") as w:
                tools = await w.list_tools(deadline_s=8)
                out[f"{label}_tools"] = tools
                if label == "factory" and "view" in w.tools:
                    if _required_args(w.tools["view"]):
                        view = {"skipped": "view has required args",
                                "required": _required_args(w.tools["view"])}
                    else:
                        view = await w.call("view", {}, deadline_s=15)
        except Exception as e:
            out[f"{label}_error"] = f"{type(e).__name__}: {e}"[:500]
    out = scrub(out, secrets)
    d = config.NOTES_DIR / "worlds" / re.sub(r"[^A-Za-z0-9_.-]", "_", order_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "world_tools.json").write_text(json.dumps(out, indent=2))
    if any(k.endswith("_tools") for k in out):
        (config.NOTES_DIR / "world_tools.json").write_text(json.dumps(out, indent=2))
    if view is not None:
        v = scrub(view, secrets)
        (d / "view.json").write_text(json.dumps(v, indent=2))
        (config.NOTES_DIR / "view.json").write_text(json.dumps(v, indent=2))
        out["view"] = v
    events.log("world_snapshot", order_id=order_id,
               factory_tools=[t["name"] for t in out.get("factory_tools", [])],
               app_tools=[t["name"] for t in out.get("app_tools", [])],
               errors={k: v for k, v in out.items() if k.endswith("_error")},
               view=view is not None)
    return out  # includes "view" (scrubbed) when it was read
