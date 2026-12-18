"""Deployer (code, no model): start a version process for a gated pack, health-check it, switch the
route atomically (the old version keeps serving in-flight requests), then tell the world:
mark_build_complete for a new product, report_change_live for a change order.

Release (Factory contract v1): {version, product_id, repo_url, commit_sha, notes;
webhook_url + endpoints only over HTTPS}. The world call is injectable so tests never touch it."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import asyncio
import time

from harness import config, events, router, store, versions

ReleaseCall = Callable[[dict[str, Any], str, dict[str, Any]], Awaitable[Any]]


@dataclass
class Deployment:
    product_id: str
    version: str
    port: int
    previous: str | None
    release: dict[str, Any]
    result: Any = None
    notes: list[str] = field(default_factory=list)


def release_body(order: dict[str, Any], version: str, *, repo_url: str = "", commit_sha: str = "",
                 notes: str = "") -> dict[str, Any]:
    rel: dict[str, Any] = {"product_id": order["product_id"], "version": version,
                           "commit_sha": commit_sha or "unknown",
                           "notes": (notes or f"{config.HARNESS_NAME} {config.HARNESS_VERSION}")[:2000]}
    if repo_url:
        rel["repo_url"] = repo_url
    public = os.environ.get("PUBLIC_URL", "").rstrip("/")
    if order.get("transport") != "relay" and public.startswith("https://"):
        rel["webhook_url"] = f"{public}/hooks/{order['product_id']}"
        rel["endpoints"] = {"health": f"{public}/healthz"}
    return rel


async def world_release(order: dict[str, Any], tool: str, args: dict[str, Any]) -> Any:
    from harness.world import WorldClient
    w = order.get("world") or {}
    async with WorldClient(w["mcp_url"], w["factory_token"], label=f"{order['order_id']}:factory") as c:
        return await c.call(tool, args, deadline_s=60)


AUTO_RELEASE_FRACTION = float(os.environ.get("HOLD_AUTO_FRACTION", "0.6"))


def _build_deadline(order: dict[str, Any]) -> float:
    from harness.factory import db
    row = db.query_one("SELECT build_deadline FROM factory_orders WHERE order_id=?", (order["order_id"],))
    if row and row["build_deadline"]:
        return float(row["build_deadline"])
    return time.time() + 600.0                   # unknown: hold at most 6 minutes (60% of 10)


async def hold_for_review(order: dict[str, Any], version: str, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                          clock: Callable[[], float] = time.time) -> str:
    """HOLD_RELEASE=1, new product only: the version is already live behind the router; wait for
    var/release-<order_id>.go (scripts/release.sh) before mark_build_complete, or auto-release at
    AUTO_RELEASE_FRACTION of the time left until the build deadline. Returns "go" | "auto" | "off"."""
    if os.environ.get("HOLD_RELEASE") != "1" or order.get("kind") == "change":
        return "off"
    oid = order["order_id"]
    go = config.VAR_DIR / f"release-{oid}.go"
    start, deadline = clock(), _build_deadline(order)
    auto_at = start + AUTO_RELEASE_FRACTION * max(0.0, deadline - start)
    iso = lambda t: time.strftime("%H:%M:%S UTC", time.gmtime(t))   # noqa: E731
    events.log("release_hold", order_id=oid, version=version, go_file=str(go), level="WARNING",
               build_deadline=iso(deadline), auto_release_at=iso(auto_at), manual=f"scripts/release.sh {oid}")
    store.update_order(oid, stage="review_hold", note=f"version {version} ready; waiting for {go.name}; "
                                                      f"auto-release at {iso(auto_at)}")
    last = 0.0
    while not go.exists():
        now = clock()
        if now >= auto_at:
            events.log("release_auto", order_id=oid, level="WARNING",
                       reason=f"{int(AUTO_RELEASE_FRACTION * 100)}% of the remaining build time used")
            return "auto"
        if now - last >= 30:
            last = now
            events.log("release_countdown", order_id=oid, auto_release_in_s=int(auto_at - now))
        await sleep(1)
    events.log("release_go", order_id=oid)
    return "go"


async def deploy(order: dict[str, Any], pack_dir: Path, version: str, *, repo_url: str = "",
                 commit_sha: str = "", notes: str = "", release_call: ReleaseCall | None = None,
                 start: Callable[..., Awaitable[int]] | None = None,
                 extra_env: dict[str, str] | None = None) -> Deployment:
    pid = order["product_id"]
    start = start or versions.start
    port = await start(pid, version, pack_dir=pack_dir, extra_env=extra_env)
    prev = router.switch(pid, version, port, order["order_id"])
    rel = release_body(order, version, repo_url=repo_url, commit_sha=commit_sha, notes=notes)
    dep = Deployment(pid, version, port, prev, rel)
    w = order.get("world") or {}
    if not (config.world_url_ok(w.get("mcp_url")) and w.get("factory_token")) and release_call is None:
        dep.notes.append("synthetic world: release call skipped")
        events.log("release", action="switch_only", order_id=order["order_id"], version=version)
        return dep
    call = release_call or world_release
    if release_call is None:
        await hold_for_review(order, version)
    if order.get("kind") == "change":
        args = {"order_id": order["order_id"], "version": version, "commit_sha": rel["commit_sha"]}
        if "endpoints" in rel:
            args["endpoints"] = rel["endpoints"]
        dep.result = await call(order, "report_change_live", args)
    else:
        dep.result = await call(order, "mark_build_complete",
                                {"order_id": order["order_id"], "release": rel})
    events.log("release", action="report_change_live" if order.get("kind") == "change"
               else "mark_build_complete", order_id=order["order_id"], version=version,
               from_version=prev, release=rel)
    return dep
