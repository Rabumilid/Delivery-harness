"""Declared reads -> snapshot. Reads go only through manifest read tools. A failed read (5xx,
timeout, bad shape) is retried with backoff inside the budget and then raises ReadFailed, which the
runtime turns into `deferred` + retry queue. A read failure is never a policy decision."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Awaitable, Callable

from harness.kernel.manifest import Manifest
from harness.kernel.rules import get_path
from harness.world import WorldError


class ReadFailed(Exception):
    pass


DATE_ARGS = ("$today", "$tomorrow", "$now")      # jobs: the client's date / time (set by the kernel)


def _arg_value(src: Any, snap: dict[str, Any]) -> Any:
    if isinstance(src, dict) and "lit" in src:
        return src["lit"]
    if isinstance(src, dict) and isinstance(src.get("path"), str):
        src = src["path"]
    if isinstance(src, str) and src in DATE_ARGS:
        return (snap.get("payload") or {}).get(src[1:])
    if isinstance(src, str) and src.startswith("$") and "." in src:     # "$payload.id" = "payload.id"
        src = src[1:]
    elif isinstance(src, str) and src.startswith("$") and src[1:] in (snap.get("payload") or {}):
        return (snap.get("payload") or {})[src[1:]]                     # "$id" = payload.id
    if isinstance(src, str) and src.startswith("snapshot."):
        src = "snap." + src[9:]
    if isinstance(src, str) and src.startswith("snap."):
        src = src[5:]
    if isinstance(src, str) and "." in src and src.split(".", 1)[0] in snap:
        return get_path(snap, src)
    return src


def _shape_ok(res: Any, expect: str) -> tuple[bool, Any]:
    if expect == "any":
        return True, res
    if expect == "object":
        return isinstance(res, dict), res
    if isinstance(res, list):
        return True, res
    if isinstance(res, dict):   # {"items": [...]} style wrappers
        lists = [v for v in res.values() if isinstance(v, list)]
        if len(lists) == 1:
            return True, lists[0]
    return False, res


async def read_one(world: Any, tool: str, args: dict[str, Any], *, expect: str, deadline: float,
                   per_call_s: float = 10.0, clock: Callable[[], float] = time.monotonic,
                   sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                   backoff_s: float = 0.25) -> tuple[bool, Any]:
    """(found, value). found=False for a definite 'not found' (non-retryable error)."""
    attempt = 0
    last = "no attempt"
    while True:
        left = deadline - clock()
        if left <= 0:
            raise ReadFailed(f"{tool}: {last}")
        try:
            res = await asyncio.wait_for(world.call(tool, args), timeout=min(per_call_s, left))
            ok, val = _shape_ok(res, expect)
            if ok:
                return True, val
            last = f"unexpected shape ({type(res).__name__})"
        except WorldError as e:
            if not e.retryable:
                return False, str(e.message)[:200]
            last = str(e.message)[:200]
        except (asyncio.TimeoutError, OSError, ConnectionError) as e:
            last = f"{type(e).__name__}"
        attempt += 1
        wait = min(backoff_s * (2 ** (attempt - 1)), 2.0)
        if clock() + wait >= deadline:
            raise ReadFailed(f"{tool}: {last}")
        await sleep(wait)


async def gather(world: Any, man: Manifest, specs: list[dict[str, Any]], payload: dict[str, Any], *,
                 deadline: float, log: Callable[..., None] | None = None, **kw: Any) -> dict[str, Any]:
    snap: dict[str, Any] = {"payload": payload}
    id_re = re.compile(man.id_pattern)
    for spec in specs:
        role, name = spec.get("role", ""), spec.get("as") or spec.get("role", "")
        optional = bool(spec.get("optional"))
        rb = man.reads.get(role)
        if rb is None:
            raise ReadFailed(f"no read binding for {role}")
        args: dict[str, Any] = {}
        missing = False
        for k, src in (spec.get("args") or {}).items():
            v = _arg_value(src, snap)
            if v is None or v == "":
                missing = True
                break
            if isinstance(v, str) and not id_re.match(v) and not (isinstance(src, dict) and "lit" in src):
                missing = True     # never send a non-id string (could be customer text) to a tool
                break
            args[rb.rename.get(k, k)] = v
        if missing:
            snap[name] = None
            if log:
                log("kernel.read_skipped", role=role, reason="input missing or not an id")
            continue
        found, val = await read_one(world, rb.tool, args, expect=rb.expect, deadline=deadline, **kw)
        if not found:
            if not optional and log:
                log("kernel.read_not_found", role=role, tool=rb.tool, error=val)
            snap[name] = None
            continue
        snap[name] = val
    return snap
