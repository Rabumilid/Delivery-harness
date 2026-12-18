"""Shape probing: turn saved payload samples into observations (offline), or call READ tools on
the practice copy (live) within a hard budget.

Live probe rules: only tools classified read with high confidence and available to the factory
token; never a write, harness or unknown tool. Budget: per-call timeout, max calls, max wall time.
Everything skipped is reported with a reason.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from harness import events
from harness.factory.profile.models import Observation, ProbeReport, ToolProfile
from harness.factory.profile.view import unwrap

CallFn = Callable[[str, dict[str, Any]], Awaitable[Any]]


def observations_from_samples(samples_dir: Path, tool_names: set[str] | None = None,
                              per_tool: int = 5) -> list[Observation]:
    """notes/payload_samples/world.<tool>/*.json ({args, result}) -> observations."""
    out: list[Observation] = []
    if not samples_dir.exists():
        return out
    for d in sorted(samples_dir.glob("world.*")):
        tool = d.name.split(".", 1)[1]
        if tool_names is not None and tool not in tool_names:
            continue
        for f in sorted(d.glob("*.json"))[:per_tool]:
            try:
                rec = json.loads(f.read_text())
            except ValueError:
                continue
            resp = unwrap(rec.get("result"))
            if resp is None or (isinstance(rec.get("result"), dict)
                                and rec["result"].get("ok") is False):
                continue
            out.append(Observation(tool=tool, args=rec.get("args") or {}, response=resp,
                                   source="sample"))
    return out


def harvest_ids(obj: Any, default_entity: str = "") -> dict[str, set[str]]:
    """entity -> ids seen: keys 'id' (the response's entity) and '<entity>_id'."""
    found: dict[str, set[str]] = {}

    def add(entity: str, v: Any) -> None:
        if isinstance(v, str) and 0 < len(v) <= 80 and entity:
            found.setdefault(entity, set()).add(v)
        elif isinstance(v, list):
            for x in v:
                if isinstance(x, str):
                    add(entity, x)

    def walk(o: Any, entity: str) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "id":
                    add(entity, v)
                elif k.endswith("_id"):
                    add(k[:-3], v)
                elif k.endswith("_ids"):
                    add(k[:-4], v)
                walk(v, k if isinstance(v, dict) and k.isalpha() else entity)
        elif isinstance(o, list):
            for v in o:
                walk(v, entity)
    walk(obj, default_entity)
    return found


async def probe_practice(call: CallFn, tools: list[ToolProfile], *,
                         seeds: dict[str, list[str]] | None = None, max_calls: int = 30,
                         per_call_timeout_s: float = 10.0, wall_s: float = 90.0,
                         per_tool: int = 3,
                         clock: Callable[[], float] = time.monotonic
                         ) -> tuple[list[Observation], ProbeReport]:
    report = ProbeReport()
    obs: list[Observation] = []
    t0 = clock()
    known: dict[str, set[str]] = {k: set(v) for k, v in (seeds or {}).items()}
    eligible: list[ToolProfile] = []
    for t in tools:
        if t.access != "read" or t.confidence != "high":
            report.skipped.append({"tool": t.name, "reason": f"not a high-confidence read "
                                   f"({t.access}/{t.confidence})"})
        elif "factory" not in t.available_to:
            report.skipped.append({"tool": t.name, "reason": "not available to the factory token"})
        else:
            eligible.append(t)
    done: dict[str, int] = {}
    tried: set[tuple[str, str]] = set()

    def budget_left() -> str | None:
        if report.calls >= max_calls:
            return f"max {max_calls} calls reached"
        if clock() - t0 >= wall_s:
            return f"max {wall_s:.0f} s wall time reached"
        return None

    async def one(t: ToolProfile, args: dict[str, Any]) -> None:
        key = (t.name, json.dumps(args, sort_keys=True))
        if key in tried:
            return
        tried.add(key)
        report.calls += 1
        try:
            resp = await asyncio.wait_for(call(t.name, args), per_call_timeout_s)
        except Exception as e:  # 503, timeout, tool error: the probe goes on
            report.errors.append({"tool": t.name, "args": json.dumps(args)[:200],
                                  "error": f"{type(e).__name__}: {str(e)[:200]}"})
            return
        done[t.name] = done.get(t.name, 0) + 1
        obs.append(Observation(tool=t.name, args=args, response=resp, source="probe"))
        for ent, ids in harvest_ids(resp, t.entity).items():
            known.setdefault(ent, set()).update(ids)

    progress = True
    while progress:
        progress = False
        for t in eligible:
            if done.get(t.name, 0) >= per_tool:
                continue
            if not t.required:
                if (t.name, "{}") not in tried:
                    if (why := budget_left()):
                        report.skipped.append({"tool": t.name, "reason": why})
                        continue
                    await one(t, {})
                    progress = True
                continue
            if any(a not in t.id_args for a in t.required):
                continue  # needs non-id arguments we cannot invent safely
            # every required arg is an id: try harvested values (one arg tools only for now)
            if len(t.required) != 1:
                continue
            arg = t.required[0]
            for v in sorted(known.get(t.id_args[arg], set())):
                if done.get(t.name, 0) >= per_tool:
                    break
                if (t.name, json.dumps({arg: v}, sort_keys=True)) in tried:
                    continue
                if (why := budget_left()):
                    report.skipped.append({"tool": t.name, "reason": why})
                    break
                await one(t, {arg: v})
                progress = True
    for t in eligible:
        if not done.get(t.name) and not any(s["tool"] == t.name for s in report.skipped):
            if t.required and any(a not in t.id_args for a in t.required):
                reason = f"needs non-id arguments {[a for a in t.required if a not in t.id_args]}"
            elif t.required:
                reason = "no ids harvested for its arguments"
            else:
                reason = "call failed"
            report.skipped.append({"tool": t.name, "reason": reason})
    report.seconds = round(clock() - t0, 3)
    events.log("profile.probe", calls=report.calls, seconds=report.seconds,
               skipped=len(report.skipped), errors=len(report.errors))
    return obs, report
