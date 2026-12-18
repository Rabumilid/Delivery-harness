"""The kernel's safe pack: built from the world profile alone, no model, no client rules. Every
delivery is handed to a person (note + status when the world has those tools), nothing else, no
money. It is the release of last resort when no generated version passes the safety checks."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from harness.factory.profile.models import ToolProfile, WorldProfile

PERSON_WORDS = ("person", "human", "agent", "staff", "escalat", "manual", "review", "pending", "hold")


def _first(tools: list[ToolProfile], role: str) -> ToolProfile | None:
    return next((t for t in tools if role in t.roles and "app" in (t.available_to or ["app"])), None)


def _entity_arg(t: ToolProfile) -> str | None:
    return next(iter(t.id_args), None) or next((r for r in t.required if r.endswith("_id")), None)


def _text_arg(t: ToolProfile) -> str | None:
    return next(iter(t.text_args), None) or next(
        (r for r in t.required if r in ("body", "text", "note", "message", "content")), None)


def safe_pack_files(profile: WorldProfile) -> dict[str, str]:
    """{relative path: text} for a hand-off-only pack."""
    tools = profile.tools
    note = _first(tools, "message.note") or _first(tools, "message.reply")
    status = _first(tools, "status.set")
    kinds = [k.name for k in profile.view.kinds if k.channel == "delivery"] or ["ticket.created"]
    man_tools: dict[str, Any] = {}
    bindings: dict[str, Any] = {}
    effects: dict[str, Any] = {}
    status_value = ""
    if note and _entity_arg(note) and _text_arg(note):
        man_tools[note.name] = {"access": "write"}
        args = {_entity_arg(note): "$entity", _text_arg(note): "$body"}
        if note.idempotency_arg:
            args[note.idempotency_arg] = "$idem"
        bindings["note"] = {"tool": note.name, "args": args}
        effects["note"] = {"role": "message.note"}
    if status and _entity_arg(status):
        sarg = next((a for a in status.enum_args), None) or next(
            (r for r in status.required if "status" in r), None)
        values = status.enum_args.get(sarg, []) if sarg else []
        status_value = next((v for v in values if any(w in v.lower() for w in PERSON_WORDS)), "")
        if sarg and status_value:
            man_tools[status.name] = {"access": "write"}
            args = {_entity_arg(status): "$entity", sarg: "$status"}
            if status.idempotency_arg:
                args[status.idempotency_arg] = "$idem"
            bindings["set_status"] = {"tool": status.name, "args": args}
            effects["set_status"] = {"role": "status.set"}
    delivery_kinds = []
    for k in kinds:
        ent = k.split(".")[0]
        delivery_kinds.append({"kind": k, "entity": ent, "entity_key": f"payload.{ent}_id",
                               "gather": []})
    mold = {
        "version": "0.0.1-safe",
        "client": {"name": profile.view.title or "client", "note": "safe hand-off pack"},
        "delivery_kinds": delivery_kinds,
        "effects": effects,
        "handoff": {"note_effect": "note", "status_effect": "set_status" if "set_status" in bindings else "",
                    "status": status_value or "with_person", "note_template": "handoff_note"},
        "replies": {"effect": "note"},    # the safe pack never replies to the customer
        "rules": [{"id": "safe-handoff", "priority": 1, "kind": "*",
                   "then": [{"handoff": "handled by a person (safe release)"}],
                   "default": True, "reason": "no generated version passed the safety checks"}],
        "changelog": [{"version": "0.0.1-safe", "summary": "hand-off only"}],
    }
    templates = {"handoff_note": "Handed to a person: {reason}. No money moved."}
    manifest = {"tools": man_tools, "reads": {}, "bindings": bindings}
    return {"mold.yaml": yaml.safe_dump(mold, sort_keys=False),
            "pack/templates.yaml": yaml.safe_dump(templates, sort_keys=False),
            "pack/manifest.yaml": yaml.safe_dump(manifest, sort_keys=False)}


def write_safe_pack(root: Path, profile: WorldProfile) -> Path:
    root = Path(root)
    for rel, text in safe_pack_files(profile).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root
