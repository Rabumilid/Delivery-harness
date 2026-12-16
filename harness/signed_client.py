"""MCP client that signs every request like Sim Hours does. Used by tests and the local replay."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def sign_headers(secret: str, body: bytes, t: int | None = None) -> dict[str, str]:
    t = int(time.time()) if t is None else t
    v1 = hmac.new(secret.encode(), str(t).encode() + b"." + body, hashlib.sha256).hexdigest()
    return {"Authorization": f"Bearer {secret}", "X-SimHours-Signature": f"t={t},v1={v1}"}


@asynccontextmanager
async def signed_client(url: str, secret: str) -> AsyncIterator[Client]:
    async def sign(request: httpx2.Request) -> None:
        body = request.content
        for k, v in sign_headers(secret, body).items():
            request.headers[k] = v

    http = httpx2.AsyncClient(event_hooks={"request": [sign]},
                              timeout=httpx2.Timeout(30, read=180))
    async with http:
        async with Client(streamable_http_client(url, http_client=http)) as c:
            yield c


async def call(c: Client, tool: str, **args: Any) -> dict[str, Any]:
    r = await c.call_tool(tool, args)
    if r.is_error:
        raise RuntimeError(f"{tool} error: {r.content}")
    if r.structured_content is not None:
        sc = r.structured_content
        return sc.get("result", sc) if set(sc) == {"result"} else sc
    return json.loads(r.content[0].text)
