"""Agent stages for the factory orchestrator (S5): discovering (profile + intake + interview),
molding (mold writer + deterministic critic + manifest), planning (deterministic issues),
examining (holdouts in the separate checks store), building (calcs, templates, job handlers).
The gate (gating) is added separately; without it the orchestrator releases the safe fallback.

Tests and rehearsals inject their own services with configure(Services(...))."""
from __future__ import annotations

from typing import Any

from harness.factory.agents.common import Services, default_services
from harness.factory.orchestrator import StageCtx, StageResult

_SVC: Services | None = None


def configure(svc: Services | None) -> None:
    global _SVC
    _SVC = svc


def services() -> Services:
    global _SVC
    if _SVC is None:
        _SVC = default_services()
    return _SVC


async def discovering(ctx: StageCtx) -> StageResult:
    from harness.factory.agents.discovery import run_discovery
    return await run_discovery(services(), ctx)


async def molding(ctx: StageCtx) -> StageResult:
    from harness.factory.agents.molding import run_molding
    return await run_molding(services(), ctx)


async def planning(ctx: StageCtx) -> StageResult:
    from harness.factory.agents.planner import run_planning
    return await run_planning(services(), ctx)


async def examining(ctx: StageCtx) -> StageResult:
    from harness.factory.agents.examiner import run_examining
    return await run_examining(services(), ctx)


async def building(ctx: StageCtx) -> StageResult:
    from harness.factory.agents.builder import run_building
    return await run_building(services(), ctx)


def stages() -> dict[str, Any]:
    out: dict[str, Any] = {"discovering": discovering, "molding": molding, "planning": planning,
                           "examining": examining, "building": building}
    try:
        from harness.factory import gate      # minimal gate (next step)
        out["gating"] = gate.gating
    except ImportError:
        pass
    return out
