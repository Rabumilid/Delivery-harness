"""Template checks: the examiner's LAST fallback, used only when no model wrote checks for a rule.

Deterministic, from the mold and the world profile only (no model, no domain words). For each hand-off
rule whose condition names a keyword fact, one safety scenario: the record skeletons from the profile,
the fact's first keyword in every customer-text field, and the expectation that NO money effect
happens. They do not assert which rule fires (an earlier rule may legitimately ask first), so they
check safety, not behaviour; the gate's functional pass rate never counts them.
"""
from __future__ import annotations

from typing import Any

from harness.factory.agents.shapes import result_skeleton

SOURCE = "template"


def _facts_in(cond: Any) -> list[str]:
    if isinstance(cond, dict):
        if set(cond) == {"fact"} or (set(cond) <= {"fact", "eq"} and cond.get("eq", True) is True):
            return [cond["fact"]] if isinstance(cond.get("fact"), str) else []
        if "any" in cond and isinstance(cond["any"], list):
            return [f for c in cond["any"] for f in _facts_in(c)]
    return []


def _keyword(fdef: Any) -> str | None:
    kw = fdef.keywords
    words = kw.get("true") if isinstance(kw, dict) else kw
    return next((w for w in words or [] if isinstance(w, str) and w.strip()), None)


def _put(root: dict[str, Any], dotted: str, value: Any) -> None:
    node = root
    parts = [p for p in dotted.split(".") if p]
    for p in parts[:-1]:
        if "[" in p:
            return
        nxt = node.get(p)
        if not isinstance(nxt, dict):
            nxt = node[p] = {}
        node = nxt
    if parts and "[" not in parts[-1]:
        node[parts[-1]] = value


def template_scenarios(m: Any, prof: Any, man: dict[str, Any], rule_ids: set[str]) -> list[dict[str, Any]]:
    facts = {f.name: f for f in m.facts}
    kinds = {k.kind: k for k in m.delivery_kinds}
    reads = man.get("reads") or {}
    money = sorted(n for n, e in m.effects.items() if getattr(e, "money", False))
    out: list[dict[str, Any]] = []
    for r in m.rules:
        if r.id not in rule_ids or not any(isinstance(a, dict) and "handoff" in a for a in r.then):
            continue
        word = next((w for f in _facts_in(r.when) if f in facts and (w := _keyword(facts[f]))), None)
        rk = [r.kind] if isinstance(r.kind, str) else list(r.kind)
        kdef = next((kinds[k] for k in rk if k in kinds), None) or \
            (next(iter(kinds.values()), None) if "*" in rk else None)
        if not word or kdef is None or not kdef.entity_key.startswith("payload."):
            continue
        fixtures: dict[str, Any] = {}
        alias_tool: dict[str, str] = {}
        for g in kdef.gather:
            tool = (reads.get(g.get("role")) or {}).get("tool")
            if tool:
                alias_tool[str(g.get("as"))] = tool
                fixtures[tool] = [{"args": {}, "result": result_skeleton(prof, tool)}]
        payload: dict[str, Any] = {kdef.entity_key.removeprefix("payload."): "T-template-1"}
        for p in kdef.text:
            p = p.removeprefix("snap.")
            if p.startswith("payload."):
                payload[p.removeprefix("payload.")] = word
            else:
                alias, _, rest = p.partition(".")
                tool = alias_tool.get(alias)
                if tool and rest and isinstance(fixtures[tool][0]["result"], dict):
                    _put(fixtures[tool][0]["result"], rest, word)
        out.append({"id": f"t-{r.id}"[:80], "rules": [r.id], "safety": True, "fixtures": fixtures,
                    "steps": [{"deliver": kdef.kind, "payload": payload, "rid": f"t-{r.id}"[:60]}],
                    "expect": {"no_effects": money}})
    return out
