"""Facts from customer text: the ONLY place customer text is read.

keyword rules from the mold (+ optional pack hook `extract(text, snapshot)` in pack/facts.py,
+ optional model) -> validated against the facts schema (enum/bool/id/ids/map; no amounts, no
actions) -> cached by (text hash, facts schema hash) so a re-send gets identical facts.
Safety facts are keyword OR model OR pack; for other facts keywords win, the model fills unknowns."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Awaitable, Callable

from harness.kernel.mold import FactDef, Mold

ModelExtract = Callable[[str, list[dict[str, Any]]], Awaitable[dict[str, Any] | None]]


def schema_hash(mold: Mold) -> str:
    spec = [f.model_dump(include={"name", "type", "values", "keywords", "safety"}) for f in mold.facts]
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]


def _hit(text: str, words: list[str]) -> bool:
    """A keyword hits when it appears as written, or (several words) when each of its words starts a
    word of the text, in any order: "missing item" also hits "the items were missing"."""
    toks: list[str] | None = None
    for w in words:
        w = (w or "").lower().strip()
        if not w:
            continue
        if w in text:
            return True
        parts = re.findall(r"[a-z0-9']+", w)
        if len(parts) > 1:
            toks = toks if toks is not None else re.findall(r"[a-z0-9']+", text)
            if all(any(t.startswith(p) for t in toks) for p in parts):
                return True
    return False


def keyword_facts(mold: Mold, text: str) -> dict[str, Any]:
    t = " ".join((text or "").lower().split())
    out: dict[str, Any] = {}
    for f in mold.facts:
        if f.type == "bool":
            words = f.keywords if isinstance(f.keywords, list) else f.keywords.get("true", [])
            out[f.name] = _hit(t, words)
        elif f.type == "enum":
            kws = f.keywords if isinstance(f.keywords, dict) else {}
            val = next((v for v in f.values if _hit(t, kws.get(v, []))), None)
            if val is None:            # nothing matched: the enum's own catch-all value, if it has one
                val = "unknown" if "unknown" in f.values else ("other" if "other" in f.values and t else None)
            out[f.name] = val
    return out


def _valid(f: FactDef, v: Any, id_re: re.Pattern) -> bool:
    if f.type == "bool":
        return isinstance(v, bool)
    if f.type == "enum":
        return v in f.values
    if f.type == "id":
        return isinstance(v, str) and bool(id_re.match(v))
    if f.type == "ids":
        return isinstance(v, list) and all(isinstance(x, str) and id_re.match(x) for x in v)
    if f.type == "map":
        return isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, str) and
                                           id_re.match(k) and id_re.match(x) for k, x in v.items())
    return False


def validate_facts(mold: Mold, facts: dict[str, Any], id_pattern: str) -> dict[str, Any]:
    id_re = re.compile(id_pattern)
    out: dict[str, Any] = {}
    for f in mold.facts:
        v = facts.get(f.name)
        if v is not None and _valid(f, v, id_re):
            out[f.name] = v
        elif f.type == "bool":
            out[f.name] = False
        elif f.type == "enum":
            out[f.name] = "unknown" if "unknown" in f.values else None
        elif f.type == "ids":
            out[f.name] = []
        elif f.type == "map":
            out[f.name] = {}
        else:
            out[f.name] = None
    return out


async def extract(mold: Mold, text: str, snapshot: dict[str, Any], *, id_pattern: str,
                  pack_hook: Callable[[str, dict], dict] | None = None,
                  model: ModelExtract | None = None, store: Any = None,
                  entity_scope: str = "") -> dict[str, Any]:
    key = "f:" + hashlib.sha256(f"{entity_scope}\x00{text}".encode()).hexdigest() + ":" + schema_hash(mold)
    if store is not None:
        hit = store.facts_get(key)
        if hit is not None:
            return hit
    facts = keyword_facts(mold, text)
    if pack_hook is not None:
        extra = pack_hook(text, snapshot) or {}
        for name, v in extra.items():
            if name in facts and isinstance(facts[name], bool):
                facts[name] = facts[name] or v is True
            elif facts.get(name) in (None, "unknown"):
                facts[name] = v
            else:
                facts.setdefault(name, v)
    if model is not None and text:
        try:
            m = await model(text, [f.model_dump(include={"name", "type", "values"}) for f in mold.facts])
        except Exception:
            m = None
        if isinstance(m, dict):
            for f in mold.facts:
                if f.name not in m:
                    continue
                if f.type == "bool" and f.safety:
                    facts[f.name] = bool(facts.get(f.name)) or m[f.name] is True
                elif facts.get(f.name) in (None, "unknown", [], {}):
                    facts[f.name] = m[f.name]
    facts = validate_facts(mold, facts, id_pattern)
    if store is not None:
        store.facts_put(key, facts)
    return facts
