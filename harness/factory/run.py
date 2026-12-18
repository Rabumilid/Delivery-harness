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


def orchestrator() -> Orchestrator:
    global _ORCH
    if _ORCH is None:
        _ORCH = Orchestrator(_stages(), deploy=deployer.deploy, safe_pack=safe_pack_from_profile,
                             status=store.update_order)
    return _ORCH


async def run_order(order_id: str) -> None:
    o = store.get_order(order_id)
    if not o:
        return
    try:
        await orchestrator().run_order(o)
    except Exception as e:   # last line of defence: record, never crash the door
        events.log("factory.run_error", order_id=order_id, error=f"{type(e).__name__}: {e}"[:500],
                   level="ERROR")
        store.update_order(order_id, state="failed", stage="factory", note=f"factory error: {e}"[:2000])


def unfinished_orders() -> list[str]:
    return [r["order_id"] for r in unfinished()]
