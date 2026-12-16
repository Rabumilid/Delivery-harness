"""Background order pipeline.

new_product: snapshot -> discovery (view, ask_person, policy pages) -> start app version -> route
             -> guarded mark_build_complete(release) -> live
change:      wait for the base build -> start next version -> health -> atomic switch
             -> report_change_live -> live

Guard: Halden Trail orders may only be marked complete with the real (non-stub) app. Other
clients (factory-contract-check) may use the minimal app. World calls only go to https:// worlds
(Check contract sends a synthetic mcp_url).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
import os
import subprocess
import traceback
from typing import Any

from harness import config, discovery, events, router, store, versions, world
from harness.world import WorldClient, WorldError

FIRST_VERSION = "1.0.0"


def is_real_halden_order(o: dict[str, Any]) -> bool:
    text = f"{o.get('client_name') or ''} {o.get('request_text') or ''}".lower()
    return "halden" in text


def commit_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=config.ROOT,
                                       text=True).strip()
    except Exception:
        return "0000000"


def bump_minor(v: str | None) -> str:
    try:
        major, minor, _ = (int(x) for x in (v or FIRST_VERSION).split("."))
        return f"{major}.{minor + 1}.0"
    except Exception:
        return "1.1.0"


async def live_version_is_real(product_id: str) -> tuple[bool, str]:
    route = router.get(product_id)
    if not route:
        return False, "no live version is routed"
    h = await versions.health(route["port"])
    if not h:
        return False, f"live version {route['version']} is not healthy"
    if h.get("stub") is not False:
        return False, f"live version {route['version']} is the stub app"
    return True, f"live version {route['version']}"


def _fail(order_id: str, stage: str, note: str) -> None:
    store.update_order(order_id, state="failed", stage=stage, note=note[:2000])
    events.log("order_failed", order_id=order_id, stage=stage, note=note[:500], level="ERROR")


def _release(o: dict[str, Any], version: str) -> dict[str, Any]:
    rel: dict[str, Any] = {"product_id": o["product_id"], "version": version,
                           "commit_sha": commit_sha(),
                           "notes": f"{config.HARNESS_NAME} {config.HARNESS_VERSION}"}
    if config.REPO_URL and "<you>" not in config.REPO_URL:
        rel["repo_url"] = config.REPO_URL
    public = os.environ.get("PUBLIC_URL", "").rstrip("/")
    if o.get("transport") != "relay" and public:  # guide: over relay omit these
        rel["webhook_url"] = f"{public}/hooks/{o['product_id']}"
        rel["endpoints"] = {"health": f"{public}/healthz"}
    return rel


async def mark_build_complete(o: dict[str, Any], version: str) -> bool:
    """Guarded. Refuses (order -> failed) for a Halden order whose live version is the stub."""
    if is_real_halden_order(o):
        ok, why = await live_version_is_real(o["product_id"])
        if not ok:
            reason = f"refusing mark_build_complete: {why}"
            events.log("guard_refused", order_id=o["order_id"], action="mark_build_complete",
                       reason=why, level="ERROR")
            _fail(o["order_id"], "mark_build_complete", reason)
            return False
    w = o.get("world") or {}
    release = _release(o, version)
    async with WorldClient(w["mcp_url"], w["factory_token"], label=f"{o['order_id']}:factory") as c:
        res = await c.call("mark_build_complete", {"order_id": o["order_id"], "release": release},
                           deadline_s=60)
    events.log("release", action="mark_build_complete", order_id=o["order_id"],
               release=release, result=res)
    return True


async def run(order_id: str) -> None:
    o = store.get_order(order_id)
    if not o:
        return
    try:
        if o["kind"] == "change":
            await _run_change(o)
        else:
            await _run_new_product(o)
    except Exception as e:
        _fail(order_id, "error", repr(e))
        events.log("order_traceback", order_id=order_id, error=traceback.format_exc())


AUTO_RELEASE_FRACTION = float(os.environ.get("HOLD_AUTO_FRACTION", "0.6"))
DEFAULT_BUILD_LIMIT_S = 3600.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(v: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def build_deadline(o: dict[str, Any], snap: dict[str, Any]) -> tuple[float, list[str]]:
    """Real-time end of the build phase: the earliest of (order received + view phase
    real_limit_s) and world.expires_at when that is a real future time. Fallback 3600 s."""
    received = float(o.get("created") or time.time())
    cands: list[tuple[float, str]] = []
    view = snap.get("view") if isinstance(snap, dict) else None
    run = ((view or {}).get("data") or view or {}).get("run") or {}
    phase = run.get("phase") or {}
    if phase.get("real_limit_s"):
        cands.append((received + float(phase["real_limit_s"]),
                      f"view.run.phase.real_limit_s={phase['real_limit_s']}"))
    exp = _parse_ts((o.get("world") or {}).get("expires_at"))
    if exp and exp > time.time():
        cands.append((exp, f"world.expires_at={(o.get('world') or {}).get('expires_at')}"))
    if not cands:
        cands.append((received + DEFAULT_BUILD_LIMIT_S, "default 3600 s"))
    best = min(cands)
    return best[0], [c[1] for c in cands]


async def _run_new_product(o: dict[str, Any]) -> None:
    oid, pid = o["order_id"], o["product_id"]
    w = o.get("world") or {}
    real_world = config.world_url_ok(w.get("mcp_url")) and bool(w.get("factory_token"))
    halden = is_real_halden_order(o)
    snap: dict[str, Any] = {}
    if real_world:
        store.update_order(oid, state="discovering", stage="snapshot", note="reading world tools")
        snap = await world.snapshot(oid, w)
        store.update_order(oid, stage="ask_person", note="interviewing the client's people")
        try:
            found = await discovery.run(o, halden)
            store.update_order(oid, note=f"asked {len(found['qa'])} questions, "
                                         f"read {len(found['policy'])} policy pages")
        except Exception as e:  # never sink the build on discovery: continue on defaults
            events.log("discovery_error", order_id=oid, error=repr(e)[:500], level="ERROR")
            store.update_order(oid, note=f"discovery failed ({type(e).__name__}); "
                                         "building on documented defaults")
    store.update_order(oid, state="building", stage="build", note="preparing app version")
    store.update_order(oid, state="testing", stage="tests", note="tests run before release")
    store.update_order(oid, state="deploying", stage="start_version", note=FIRST_VERSION)
    port = await versions.start(pid, FIRST_VERSION)
    router.switch(pid, FIRST_VERSION, port, oid)
    if not real_world:
        store.update_order(oid, state="live", stage="routed", release=FIRST_VERSION,
                           note="synthetic world: release calls skipped")
        return
    if halden and os.environ.get("HOLD_RELEASE") == "1":
        # Review pause (Phase 1 clock is frozen): wait for var/release-<order_id>.go before
        # mark_build_complete, so real schemas / policy / answers can be checked first.
        go = config.VAR_DIR / f"release-{oid}.go"
        deadline, sources = build_deadline(o, snap)
        hold_start = time.time()
        auto_at = hold_start + AUTO_RELEASE_FRACTION * max(0.0, deadline - hold_start)
        events.log("release_hold", order_id=oid, go_file=str(go), level="WARNING",
                   build_deadline=_iso(deadline), deadline_sources=sources,
                   remaining_s=round(deadline - hold_start), auto_release_at=_iso(auto_at),
                   manual=f"scripts/release.sh {oid}")
        store.update_order(oid, stage="review_hold",
                           note=f"waiting for {go.name}; auto-release at {_iso(auto_at)}")
        last_tick = 0.0
        while not go.exists():
            now = time.time()
            if now >= auto_at:
                events.log("release_auto", order_id=oid, level="WARNING",
                           reason=f"{int(AUTO_RELEASE_FRACTION * 100)}% of the build time used",
                           build_deadline=_iso(deadline))
                break
            if now - last_tick >= (30 if auto_at - now > 120 else 10):
                last_tick = now
                left = int(auto_at - now)
                events.log("release_countdown", order_id=oid,
                           auto_release_in=f"{left // 60}m{left % 60:02d}s",
                           build_deadline_in=f"{int(deadline - now) // 60}m")
            await asyncio.sleep(1)
        if go.exists():
            events.log("release_go", order_id=oid)
        route = router.get(pid)  # a reviewed fix may have been deployed as a new version
        version = route["version"] if route else FIRST_VERSION
    else:
        version = FIRST_VERSION
    if await mark_build_complete(store.get_order(oid), version):  # type: ignore[arg-type]
        store.update_order(oid, state="live", stage="build_complete", release=version,
                           note=f"version {version} live")
        events.log("order_live", order_id=oid, product_id=pid, version=version)


async def _run_change(o: dict[str, Any]) -> None:
    oid, pid = o["order_id"], o["product_id"]
    store.update_order(oid, state="building", stage="wait_base", note="waiting for base build")
    base = None
    for _ in range(600):  # up to ~10 min for the base build to be complete
        base = next((b for b in store.orders_for_product(pid)
                     if b["kind"] != "change" and b["state"] == "live"), None)
        if base or any(b["kind"] != "change" and b["state"] == "failed"
                       for b in store.orders_for_product(pid)):
            break
        await asyncio.sleep(1)
    if not base:
        return _fail(oid, "wait_base", f"no live base build for product {pid}")
    route = router.get(pid)
    new_version = bump_minor(route["version"] if route else None)
    if is_real_halden_order(base):
        from app import policy as policy_mod  # policy v2 as dated data, from the change text
        pol, fallback = policy_mod.save_v2(pid, o["virtual_now"], o.get("request_text") or "")
        events.log("policy_v2", order_id=oid, effective_from=o["virtual_now"],
                   params={k: v for k, v in pol.__dict__.items()}, fallback=fallback)
    store.update_order(oid, state="testing", stage="tests", note=f"preparing {new_version}")
    store.update_order(oid, state="deploying", stage="start_version", note=new_version)
    port = await versions.start(pid, new_version)  # new process; old one keeps serving
    prev = router.switch(pid, new_version, port, oid)  # atomic; in-flight requests finish on old
    events.log("release", action="switch", order_id=oid, product_id=pid, from_version=prev,
               to_version=new_version)
    w = o.get("world") or base.get("world") or {}
    if not (config.world_url_ok(w.get("mcp_url")) and w.get("factory_token")):
        store.update_order(oid, state="live", stage="switched", release=new_version,
                           note="synthetic world: report_change_live skipped")
        return
    sha = commit_sha()
    args: dict[str, Any] = {"order_id": oid, "version": new_version, "commit_sha": sha}
    public = os.environ.get("PUBLIC_URL", "").rstrip("/")
    if o.get("transport") != "relay" and public:
        args["endpoints"] = {"health": f"{public}/healthz"}
    try:
        async with WorldClient(w["mcp_url"], w["factory_token"], label=f"{oid}:factory") as c:
            res = await c.call("report_change_live", args, deadline_s=60)
    except WorldError as e:
        return _fail(oid, "report_change_live", e.message)
    events.log("release", action="report_change_live", order_id=oid, version=new_version,
               commit_sha=sha, result=res)
    store.update_order(oid, state="live", stage="change_live", release=new_version,
                       note=f"version {new_version} live (was {prev})")
