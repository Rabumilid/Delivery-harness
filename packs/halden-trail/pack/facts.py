"""Halden Trail fact helper: which order lines (and kit part) the customer is returning.

Reads the customer's text only to SELECT among the order's own lines; returns ids only
({"lines": [line_id...], "parts": {line_id: part_id}}). Empty lines = cannot tell -> ask.
"""
from __future__ import annotations

import re

KEEP = ("keep", "keeping", "kept", "only the", "just the")


def _words(s: str, n: int = 4) -> set[str]:
    return {w for w in "".join(ch.lower() if ch.isalnum() else " " for ch in s).split()
            if len(w) >= n}


def match_items(text: str, order: dict | None) -> dict:
    if not order:
        return {"lines": [], "parts": {}}
    tw, tw3 = _words(text), _words(text, 3)
    low = text.lower()
    keeping = any(k in low for k in KEEP)
    kept_words: set[str] = set()
    for m in re.finditer(r"\b(?:keep|keeping|kept|hold(?:ing)? on to)\b([^.;!?]{0,40})", low):
        kept_words |= _words(m.group(1), 3)
    hits: list[str] = []
    parts: dict[str, str] = {}
    lines = order.get("lines") or []
    for ln in lines:
        kit = ln.get("kit_parts") or []
        name_hit = bool(_words(ln["name"]) & tw) or bool(ln.get("sku") and ln["sku"].lower() in low)
        part_hits = [p for p in kit if _words(p["name"], 3) & tw3]
        kept = [p for p in part_hits if _words(p["name"], 3) & kept_words]
        if kept and len(part_hits) > len(kept):
            part_hits = [p for p in part_hits if p not in kept]
        if kit and len(part_hits) == 1 and (keeping or len(kit) > 1):
            hits.append(ln["line_id"])
            parts[ln["line_id"]] = part_hits[0]["part_id"]
        elif kit and keeping and (name_hit or part_hits):
            return {"lines": [], "parts": {}}  # partial kit return we cannot map to one part
        elif name_hit or part_hits:
            hits.append(ln["line_id"])
    if not hits and len(lines) == 1 and not (lines[0].get("kit_parts") and keeping):
        hits = [lines[0]["line_id"]]
    return {"lines": hits, "parts": parts}
