"""Optional model labeller for tools the heuristics could not place (flag FACTORY_MODEL_LABELLER=1).

Routed through the model router (stage "labeller", fast tier). Heuristics always win on safety:
the model may upgrade (unknown -> read/write, add money or irreversible) but never downgrade
write -> read, money -> non-money, or irreversible -> reversible. A tool whose schema takes an
idempotency key or a money argument stays a write. On any router fallback: heuristics only.
"""
from __future__ import annotations

import json
import os
from typing import Any

from harness import events
from harness.factory.profile.models import ToolProfile

_ALLOWED_ROLE_PREFIXES = ("lookup.", "search.", "policy.", "approval.", "money.", "message.",
                          "notify.", "status.", "handoff.", "action.", "irreversible.")


def enabled() -> bool:
    return os.environ.get("FACTORY_MODEL_LABELLER", "0") == "1"


def _validate(d: Any) -> None:
    if not isinstance(d, dict) or d.get("access") not in ("read", "write"):
        raise ValueError("need {access: read|write, roles, money, irreversible}")
    if not isinstance(d.get("roles", []), list):
        raise ValueError("roles must be a list")


def merge(h: ToolProfile, label: dict[str, Any]) -> ToolProfile:
    """Combine a heuristic profile with a model label; never weaken a safety property."""
    t = h.model_copy(deep=True)
    access = label.get("access")
    if t.access == "unknown" and access in ("read", "write"):
        if access == "read" and (t.idempotency_arg or t.money_args):
            access = "write"
        t.access, t.confidence = access, "model"
        t.why.append(f"model label: {access}")
    model_money = bool(label.get("money"))
    model_irrev = bool(label.get("irreversible"))
    t.money = t.money or (model_money and t.access == "write")
    t.irreversible = t.irreversible or (model_irrev and t.access == "write")
    if t.access == "write" and not t.roles:
        t.roles = [r for r in label.get("roles", []) if isinstance(r, str)
                   and r.startswith(_ALLOWED_ROLE_PREFIXES) and not r.startswith(("lookup.", "search."))]
        if not t.roles:
            t.roles = ["action.unknown"]
        if not any(r.startswith(("message.", "notify.", "status.")) for r in t.roles):
            t.irreversible = True  # unknown writes stay irreversible unless clearly a message/status
    if t.access == "read" and not t.roles:
        t.roles = [r for r in label.get("roles", []) if isinstance(r, str)
                   and r.startswith(("lookup.", "search.", "policy.", "approval.get"))] \
            or [f"lookup.{t.entity or 'item'}"]
    if t.money and not any(r.startswith("money.") for r in t.roles):
        t.roles.append(f"money.{t.verb or 'move'}")
    if t.irreversible and t.access == "write" and not t.money \
            and not any(r.startswith("irreversible.") for r in t.roles):
        t.roles.append(f"irreversible.{t.verb or 'unknown'}")
    return t


async def label_unknown(tools: list[ToolProfile], router: Any) -> list[ToolProfile]:
    """Ask the model only about tools with access 'unknown' (or no roles)."""
    from harness.factory.models.router import StageFallback
    out = []
    for t in tools:
        if t.access == "harness" or (t.access != "unknown" and t.roles):
            out.append(t)
            continue
        msg = [{"role": "system", "content":
                "Classify one API tool. Reply with JSON: {\"access\": \"read\"|\"write\", "
                "\"roles\": [..], \"money\": bool, \"irreversible\": bool}. Roles use prefixes "
                "lookup., search., policy., approval., money., message., notify., status., "
                "handoff., action."},
               {"role": "user", "content": json.dumps({
                   "name": t.name, "description": t.description,
                   "arguments": list((t.input_schema.get("properties") or {}).keys())})}]
        try:
            res = await router.call("labeller", msg, validate=_validate)
            merged = merge(t, res.data)
            events.log("profile.label", tool=t.name, model=res.model_id, access=merged.access,
                       roles=merged.roles)
            out.append(merged)
        except StageFallback as e:
            events.log("profile.label", tool=t.name, fallback="heuristics_only", reason=e.reason)
            out.append(t)
    return out
