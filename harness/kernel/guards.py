"""Kernel guards: every effect is bound to a real tool call and checked BEFORE anything is sent.
The pack is never trusted. A violation turns the plan into the mold's safe action (hand-off).

Checks (FACTORY_DESIGN section 11):
  1. effect has a manifest binding; tool is a manifest write AND exists in the world's tool list;
     arguments pass the real tool schema; non-text string args match the id pattern or the enum.
  2. money: integer cents > 0, total per line <= the cap read from the snapshot, at or under the
     approval limit unless this is the approved replay, no money in schedule jobs.
  3. idempotency key = product:entity:line:action:policy_version (money keys ignore the section,
     so the same money action on the same line can never run twice).
  4. customer text never appears in arguments (only template text args carry prose, and they may
     not contain long verbatim stretches of the customer's text).
  5. a true safety fact allows no money and no irreversible effects.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from harness.kernel.bind import BindError, bind_args, coerce_numbers, idem_key, schema_errors
from harness.kernel.manifest import Manifest, is_money_effect
from harness.kernel.mold import Mold
from harness.kernel.plan import Effect
from harness.kernel.rules import get_path


@dataclass
class Call:
    effect: Effect
    tool: str
    args: dict[str, Any]
    key: str
    money: bool = False
    role: str = ""


@dataclass
class GuardCtx:
    mold: Mold
    manifest: Manifest
    world_tools: dict[str, dict[str, Any]]
    product: str
    entity: str
    policy_version: str
    snapshot: dict[str, Any]
    payload: dict[str, Any] = field(default_factory=dict)
    now: datetime | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    texts: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    schedule: bool = False


def _norm(s: str) -> str:
    return " ".join(str(s).lower().split())


def _copied(value: str, texts: list[str], long_text: bool) -> bool:
    v = _norm(value)
    for t in texts:
        t = _norm(t)
        if not t:
            continue
        if not long_text:   # ids legitimately appear in customer text; prose does not belong in args
            if len(v) >= 12 and " " in v and v in t:
                return True
        else:
            w = 40
            if any(t[i:i + w] in v for i in range(0, max(1, len(t) - w + 1), 10)) and len(t) >= w:
                return True
    return False


def _safety_on(g: GuardCtx) -> list[str]:
    return [f.name for f in g.mold.facts if f.safety and g.facts.get(f.name) is True]


def prepare(effects: list[Effect], section: str, g: GuardCtx, *, approved: bool = False
            ) -> tuple[list[Call], list[str]]:
    calls: list[Call] = []
    errs: list[str] = []
    seen: dict[str, int] = {}
    paid: dict[str, int] = {}
    id_re = re.compile(g.manifest.id_pattern)
    safety = _safety_on(g)
    ap = g.mold.approvals
    limit = g.params.get(ap.param) if ap and ap.param else None
    for e in effects:
        b = g.manifest.bindings.get(e.action)
        if b is None:
            errs.append(f"{e.action}: no binding")
            continue
        use = g.manifest.tools.get(b.tool)
        if use is None or use.access != "write":
            errs.append(f"{e.action}: {b.tool} is not a manifest write tool")
            continue
        if b.tool not in g.world_tools:
            errs.append(f"{e.action}: {b.tool} is not in the world's tools")
            continue
        money = is_money_effect(e.action, g.mold, g.manifest)
        base = idem_key(g.product, g.entity, e.line_id, e.action, g.policy_version,
                        "" if money else section)
        n = seen.get(base, 0) + 1
        seen[base] = n
        key = base if n == 1 else f"{base}:{n}"
        try:
            args, text_args = bind_args(b, e, product=g.product, entity=g.entity, idem=key,
                                        snapshot=g.snapshot, payload=g.payload, now=g.now)
        except BindError as ex:
            errs.append(str(ex))
            continue
        tool_schema = g.world_tools[b.tool]
        ta = g.manifest.tools.get(b.tool)
        if not (ta is not None and getattr(ta, "money", False)):     # money amounts are never coerced
            args = coerce_numbers(args, tool_schema, skip={k for k, v in b.args.items() if v == "$amount"})
        errs += [f"{e.action} -> {b.tool}: {m}" for m in schema_errors(args, tool_schema)]
        props = ((tool_schema.get("inputSchema") or tool_schema).get("properties") or {})
        for name, v in args.items():
            if name in text_args:
                if not isinstance(v, str) or _copied(v, g.texts, long_text=True):
                    errs.append(f"{e.action}: {name} repeats customer text")
                continue
            literal = not (isinstance(b.args.get(name), str) and str(b.args[name]).startswith("$"))
            if isinstance(v, str):
                if _copied(v, g.texts, long_text=False):
                    errs.append(f"{e.action}: {name} contains customer text")
                elif not literal and "enum" not in props.get(name, {}) and not id_re.match(v):
                    errs.append(f"{e.action}: {name} is not a valid id")
        if money:
            amt = e.params.get("amount")
            if not isinstance(amt, int) or isinstance(amt, bool) or amt <= 0:
                errs.append(f"{e.action}: amount must be positive integer cents")
            else:
                if g.schedule:
                    errs.append(f"{e.action}: schedule jobs may not move money")
                if safety:
                    errs.append(f"{e.action}: money with safety fact {safety[0]}")
                cap = get_path(g.snapshot, b.cap.replace("{line}", e.line_id)) if b.cap else None
                if not isinstance(cap, int) or isinstance(cap, bool):
                    errs.append(f"{e.action}: no integer cap at {b.cap or '(none)'}")
                else:
                    paid[e.line_id] = paid.get(e.line_id, 0) + amt
                    if paid[e.line_id] > cap:
                        errs.append(f"{e.action}: {paid[e.line_id]} cents exceeds cap {cap}")
                if isinstance(limit, int) and not approved:
                    over = amt >= limit if ap.comparison == "at_or_above" else amt > limit
                    if over:
                        errs.append(f"{e.action}: {amt} cents needs approval (limit {limit})")
        if safety and use.irreversible:
            errs.append(f"{e.action}: irreversible effect with safety fact {safety[0]}")
        calls.append(Call(e, b.tool, args, key, money, e.role))
    return calls, errs
