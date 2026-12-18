"""Run prepared calls in order. Each call is recorded under its business idempotency key; a key
already recorded is skipped (re-sends, retries and crashes never repeat an effect)."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from harness.kernel.guards import Call
from harness.kernel.rules import get_path
from harness.world import WorldError


@dataclass
class ExecResult:
    kind: str = "ok"                    # ok | retry | business
    done: list[str] = field(default_factory=list)       # keys done now or before
    failed: Call | None = None
    error: str = ""
    approval_id: str = ""
    approval_missing: bool = False


def find_approval_id(result: Any, paths: list[str]) -> str:
    for p in paths:
        v = get_path(result, p) if isinstance(result, dict) else None
        if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v):
            return str(v)
    return ""


async def run_calls(world: Any, store: Any, product: str, calls: list[Call], *, deadline: float,
                    approval_paths: list[str], log: Callable[..., None],
                    clock: Callable[[], float] = time.monotonic,
                    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                    per_call_s: float = 15.0) -> ExecResult:
    out = ExecResult()
    for c in calls:
        prev = store.effect_get(product, c.key)
        if prev is not None:
            out.done.append(c.key)
            if c.role == "approval.request":
                out.approval_id = find_approval_id(prev["result"], approval_paths)
            continue
        attempt, last = 0, ""
        while True:
            left = deadline - clock()
            if left <= 0:
                out.kind, out.failed, out.error = "retry", c, last or "out of time"
                return out
            try:
                res = await asyncio.wait_for(world.call(c.tool, c.args), timeout=min(per_call_s, left))
                break
            except WorldError as e:
                if not e.retryable:
                    log("kernel.effect_failed", product=product, key=c.key, tool=c.tool,
                        error=str(e.message)[:300])
                    out.kind, out.failed, out.error = "business", c, str(e.message)[:300]
                    return out
                last = str(e.message)[:200]
            except (asyncio.TimeoutError, OSError, ConnectionError) as e:
                last = type(e).__name__
            attempt += 1
            await sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))
        store.effect_put(product, c.key, c.tool, c.args, res)
        log("kernel.effect", product=product, key=c.key, tool=c.tool, action=c.effect.action,
            line=c.effect.line_id, amount=c.effect.params.get("amount") if c.money else None)
        out.done.append(c.key)
        if c.role == "approval.request":
            out.approval_id = find_approval_id(res, approval_paths)
            out.approval_missing = not out.approval_id
    return out
