"""Parse a world's `view` into personas, timing, components and the kinds named in the brief.

Nothing is guessed: a time zone or delivery deadline not stated in the view is 'unknown'.
"""
from __future__ import annotations

import re
from typing import Any

from harness.factory.profile.models import (UNKNOWN, KindRef, Persona, Sourced, Timing, ViewInfo)

# Explicit time-zone phrases -> IANA. Only phrases that name one zone unambiguously.
_TZ_PHRASES = {
    r"\bUS Eastern\b|\bEastern Time\b|\bAmerica/New_York\b": "America/New_York",
    r"\bUS Central\b|\bCentral Time\b|\bAmerica/Chicago\b": "America/Chicago",
    r"\bUS Mountain\b|\bMountain Time\b|\bAmerica/Denver\b": "America/Denver",
    r"\bUS Pacific\b|\bPacific Time\b|\bAmerica/Los_Angeles\b": "America/Los_Angeles",
    r"\bUTC\b|\bGMT\b": "UTC",
    r"\bIrish time\b|\bIreland time\b|\bDublin time\b": "Europe/Dublin",
    r"\bUK time\b|\bBritish time\b|\bLondon time\b|\bBST\b": "Europe/London",
    r"\bCentral European (?:Summer )?Time\b|\bCES?T\b": "Europe/Berlin",
    r"\bEastern European (?:Summer )?Time\b|\bEES?T\b": "Europe/Athens",
    r"\bEast Africa(?:n)? Time\b|\bEAT\b|\bAddis(?: Ababa)? time\b": "Africa/Addis_Ababa",
    r"\bIndia(?:n)? (?:Standard )?time\b": "Asia/Kolkata",
    r"\bJapan(?:ese)? (?:Standard )?time\b|\bJST\b": "Asia/Tokyo",
    r"\bSingapore time\b|\bSGT\b": "Asia/Singapore",
    r"\bSydney time\b|\bAEST\b|\bAEDT\b": "Australia/Sydney",
}
_IANA = re.compile(r"\b(?:Africa|America|Asia|Atlantic|Australia|Europe|Indian|Pacific)/[A-Z][A-Za-z_]+\b")
_KIND = re.compile(r"`?\b([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)\b`?")
_NOT_KIND = re.compile(r"\.(md|py|json|yaml|yml|com|org|io|net|txt|html)$")
_DEADLINE_KEYS = ("delivery_deadline_s", "deliver_deadline_s", "deadline_s", "deliver_timeout_s")
_DEADLINE_TEXT = re.compile(
    r"(?:deliver\w*|answer\w*|respond\w*)[^.]{0,80}?\bwithin\s+(\d{1,4})\s*(?:s\b|sec|seconds)",
    re.I)


def unwrap(payload: Any) -> Any:
    """Pure version of the world envelope unwrap ({ok, data:{response}}): no side effects."""
    if isinstance(payload, dict) and isinstance(payload.get("ok"), bool) and isinstance(payload.get("data"), dict):
        # the envelope may gain fields (e.g. "scoring"); "ok" + a dict "data" is enough
        data = payload.get("data")
        if isinstance(data, dict) and "response" in data and \
                set(data) <= {"status", "replayed", "response", "tool"}:
            return data["response"]
        return data
    return payload


def _sentence(text: str, start: int, end: int) -> str:
    # a sentence ends at ". " or a newline (a bare dot may be inside a kind name)
    a = max(text.rfind(". ", 0, start) + 1, text.rfind("\n", 0, start)) + 1
    b_candidates = [i for i in (text.find(". ", end), text.find("\n", end)) if i != -1]
    b = min(b_candidates) if b_candidates else len(text)
    return " ".join(text[a:b + 1].split())[:300]


def find_payload_fields(text: str) -> list[str]:
    """Backticked keys right after the word 'payload' ("payload `ticket_id`, `order_id`")."""
    out: list[str] = []
    for m in re.finditer(r"\bpayload\b", text, re.I):
        for k in re.findall(r"`([a-z][a-z0-9_]{0,40})`", text[m.end():m.end() + 120].split(")")[0]):
            if k not in out:
                out.append(k)
    return out


def find_timezone(text: str) -> Sourced:
    found: dict[str, str] = {}
    for pat, zone in _TZ_PHRASES.items():
        m = re.search(pat, text)
        if m:
            found.setdefault(zone, m.group(0))
    for m in _IANA.finditer(text):
        found.setdefault(m.group(0), m.group(0))
    if len(found) == 1:
        zone, phrase = next(iter(found.items()))
        return Sourced(value=zone, source=f"brief text: '{phrase}'")
    if len(found) > 1:
        return Sourced(value=UNKNOWN, source=f"ambiguous: {sorted(found)}")
    return Sourced(value=UNKNOWN, source="not stated in view")


def _walk(o: Any):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def find_delivery_deadline(view: dict, text: str) -> Sourced:
    for k, v in _walk(view):
        if k in _DEADLINE_KEYS and isinstance(v, (int, float)) and v > 0:
            return Sourced(value=int(v), source=f"view field {k}")
    m = _DEADLINE_TEXT.search(text)
    if m:
        return Sourced(value=int(m.group(1)), source=f"brief text: '{m.group(0)[:120]}'")
    return Sourced(value=UNKNOWN, source="not stated in view")


def find_kinds(text: str, tool_names: set[str]) -> list[KindRef]:
    out: dict[str, KindRef] = {}
    for m in _KIND.finditer(text):
        name = m.group(1)
        if name in out or _NOT_KIND.search(name) or name in tool_names or name[0].isdigit():
            continue
        ctx = _sentence(text, m.start(), m.end())
        if name.startswith("schedule."):
            channel = "schedule"
        elif re.search(r"webhook", ctx, re.I):
            channel = "webhook"
        else:
            channel = "delivery"
        out[name] = KindRef(name=name, channel=channel, context=ctx)
    return list(out.values())


def parse_view(view: Any, tool_names: set[str] | None = None) -> ViewInfo:
    v = unwrap(view)
    if not isinstance(v, dict):
        return ViewInfo()
    scen = v.get("scenario") or {}
    brief = scen.get("instruction_md") or ""
    personas = []
    for p in v.get("personas") or v.get("people") or []:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        display = p.get("display_name") or p.get("name") or ""
        name, _, title = display.partition("·")
        personas.append(Persona(
            id=str(p["id"]), name=name.strip(), title=title.strip(), role=p.get("role") or "",
            description=p.get("description") or "",
            suggested_questions=[q for q in p.get("suggested_questions") or [] if isinstance(q, str)]))
    run = v.get("run") or {}
    phase = run.get("phase") or {}
    timing = Timing(
        clock_origin=run.get("clock_origin") or UNKNOWN, duration_ms=run.get("duration_ms"),
        run_deadline_clock=run.get("deadline") or UNKNOWN, phase=phase.get("id") or UNKNOWN,
        phase_clock=phase.get("clock") or UNKNOWN, real_limit_s=phase.get("real_limit_s"),
        timezone=find_timezone(brief), delivery_deadline_s=find_delivery_deadline(v, brief))
    components = [{"id": str(c.get("id", "")), "use": str(c.get("use", "")),
                   "title": str(c.get("title", ""))}
                  for c in v.get("components") or [] if isinstance(c, dict)]
    return ViewInfo(scenario_id=scen.get("id") or UNKNOWN, title=scen.get("title") or "",
                    brief=brief, personas=personas, components=components, timing=timing,
                    kinds=find_kinds(brief, tool_names or set()), payload_fields=find_payload_fields(brief))
