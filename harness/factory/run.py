"""Wires real orders into the factory orchestrator (enabled by FACTORY_MODE=1 in the front door).

Stages available here: `discovering` builds the world profile (agents add the interview in S5),
`deploying` ships the gated pack. The agent stages (molding, planning, examining, building, gating)
come from harness.factory.agents when present; a missing stage triggers the fallback release, which
ships the kernel's safe pack built from the profile, so an order is never left unreleased."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from harness import events, store
from harness.factory import deployer
from harness.factory.orchestrator import Orchestrator, StageCtx, StageResult, unfinished
from harness.factory.profile.models import WorldProfile
from harness.factory.safe_pack import write_safe_pack


def enabled() -> bool:
    return os.environ.get("FACTORY_MODE") == "1"


async def stage_discovering(ctx: StageCtx) -> StageResult:
    from harness.factory.profile.profiler import build_live
    out = ctx.workdir / "profile"
    prof = await build_live(ctx.order_id, ctx.order.get("world") or {}, out_dir=out,
                            wall_s=min(90.0, max(5.0, ctx.left() * 0.3)))
    ctx.artifacts["profile_path"] = str(out / "world_profile.json")
    return StageResult("ok", {"profile_path": str(out / "world_profile.json"),
                              "real_limit_s": prof.view.timing.real_limit_s},
                       note=f"profile: {len(prof.tools)} tools, {len(prof.view.personas)} personas")


async def stage_deploying(ctx: StageCtx) -> StageResult:
    pick = ctx.artifacts.get("release_pack") or {}
    if not pick.get("pack_dir"):
        return StageResult("failed", note="no gated pack to deploy")
    dep = await deployer.deploy(ctx.order, Path(pick["pack_dir"]), pick.get("version") or "1.0.0",
                                repo_url=ctx.artifacts.get("repo_url", ""),
                                commit_sha=ctx.artifacts.get("commit_sha", ""))
    return StageResult("ok", {"version": dep.version, "deployed_port": dep.port},
                       note=f"version {dep.version} live" + (f" ({'; '.join(dep.notes)})" if dep.notes else ""))


def safe_pack_from_profile(ctx: StageCtx) -> Path:
    p = ctx.artifacts.get("profile_path")
    if not p or not Path(p).exists():
        raise RuntimeError("no world profile to build the safe pack from")
    prof = WorldProfile.model_validate(json.loads(Path(p).read_text()))
    return write_safe_pack(ctx.workdir / "safe-pack", prof)


def _stages() -> dict[str, Any]:
    stages: dict[str, Any] = {"discovering": stage_discovering, "deploying": stage_deploying}
    try:
        from harness.factory import agents   # S5
        stages.update(agents.stages())
    except ImportError:
        pass
    return stages


_ORCH: Orchestrator | None = None
_ROUTER: Any = None


def model_router(run_id: str = "", product_id: str = "") -> Any:
    """The factory's model router (one per process; run/product scope set per order)."""
    global _ROUTER
    from harness.factory.models.providers import default_providers
    from harness.factory.models.registry import load_registry, load_routing
    from harness.factory.models.router import ModelRouter
    if _ROUTER is None:
        _ROUTER = ModelRouter(load_registry(), load_routing(), default_providers())
    if run_id or product_id:
        _ROUTER.run_id, _ROUTER.product_id = run_id, product_id
    return _ROUTER


def _uses_openrouter() -> bool:
    return any(m.provider == "openrouter" for m in model_router().registry.models.values())


async def startup_models() -> None:
    """Refresh OpenRouter prices (6 h cache) and reconcile weekly spend. Never raises."""
    try:
        if not _uses_openrouter():
            return
        from harness.factory.models import openrouter
        if await openrouter.refresh_prices():
            global _ROUTER
            _ROUTER = None          # reload the registry with the new prices
        await openrouter.reconcile(model_router())
    except Exception as e:
        events.log("factory.models_startup_failed", error=f"{type(e).__name__}: {e}"[:300])


async def after_stage(stage: str, row: dict[str, Any]) -> None:
    """After each stage: reconcile paid spend with the gateway and log spend vs limits."""
    if not _uses_openrouter():
        return
    from harness.factory.models import openrouter
    await openrouter.reconcile(model_router(row.get("run_id") or "", row.get("product_id") or ""))


def orchestrator() -> Orchestrator:
    global _ORCH
    if _ORCH is None:
        _ORCH = Orchestrator(_stages(), deploy=deployer.deploy, safe_pack=safe_pack_from_profile,
                             status=store.update_order, after_stage=after_stage)
    return _ORCH


async def run_order(order_id: str) -> None:
    o = store.get_order(order_id)
    if not o:
        return
    try:
        await startup_models()
        await orchestrator().run_order(o)
    except Exception as e:   # last line of defence: record, never crash the door
        events.log("factory.run_error", order_id=order_id, error=f"{type(e).__name__}: {e}"[:500],
                   level="ERROR")
        store.update_order(order_id, state="failed", stage="factory", note=f"factory error: {e}"[:2000])


def unfinished_orders() -> list[str]:
    return [r["order_id"] for r in unfinished()]
