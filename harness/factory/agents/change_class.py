"""Change-diff classifier (S6): what a change order changed in the mold, and so what must be rebuilt.

  param  only parameter values/versions changed      -> data release: no code is rebuilt
  rule   rules, facts, derived values, replies, hand-off or approvals changed (no code)
                                                     -> data release: no code is rebuilt
  code   calcs, schedule jobs, delivery kinds, effects, webhooks or tool bindings changed
                                                     -> the planner rebuilds the affected items
The examiner always refreshes checks for affected rules and the gate always runs the full suite."""
from __future__ import annotations

import json
from typing import Any

PARAM = ("params",)
RULE = ("rules", "facts", "derive", "replies", "handoff", "approvals", "change_policy", "timezone")
CODE = ("calcs", "schedule_jobs", "delivery_kinds", "effects", "webhooks")
ORDER = {"none": 0, "param": 1, "rule": 2, "code": 3}


def _by_name(v: Any) -> dict[str, str]:
    if isinstance(v, list):
        return {str(x.get("name") or x.get("id") or x.get("kind") or x.get("type") or i)
                if isinstance(x, dict) else str(i): json.dumps(x, sort_keys=True, default=str)
                for i, x in enumerate(v)}
    if isinstance(v, dict):
        return {str(k): json.dumps(x, sort_keys=True, default=str) for k, x in v.items()}
    return {"": json.dumps(v, sort_keys=True, default=str)} if v not in (None, "", [], {}) else {}


def _diff(old: Any, new: Any) -> list[str]:
    a, b = _by_name(old), _by_name(new)
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def classify_change(old: dict[str, Any] | None, new: dict[str, Any], old_man: dict[str, Any] | None = None,
                    new_man: dict[str, Any] | None = None) -> dict[str, Any]:
    old = old or {}
    changed: dict[str, list[str]] = {}
    for sec in PARAM + RULE + CODE:
        d = _diff(old.get(sec), new.get(sec))
        if d:
            changed[sec] = d
    if old_man is not None and new_man is not None:
        d = _diff((old_man or {}).get("bindings"), (new_man or {}).get("bindings"))
        if d:
            changed["bindings"] = d
    cls = "none"
    for sec in changed:
        c = "param" if sec in PARAM else "rule" if sec in RULE else "code"
        if ORDER[c] > ORDER[cls]:
            cls = c
    return {"class": cls, "data_release": cls in ("param", "rule"), "changed": changed}
