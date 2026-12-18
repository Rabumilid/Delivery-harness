"""Build and write a world profile: view + classified tools + schema map + policy pages + probe.

Offline (from saved notes) or live (probe the practice copy with the factory token, read-only).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness import events
from harness.factory.profile.classify import classify_all
from harness.factory.profile.models import Observation, ProbeReport, WorldProfile
from harness.factory.profile.schema_map import build_schema_map
from harness.factory.profile.view import parse_view


def _page_id(item: Any, arg: str) -> str | None:
    """A listed page's id: 'id', the read tool's own argument name, or any '*_id' field."""
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return None
    for k in ("id", arg):
        if isinstance(item.get(k), str):
            return item[k]
    return next((v for k, v in item.items() if k.endswith("_id") and isinstance(v, str)), None)


def load_policy_pages(policy_dir: Path) -> list[dict[str, Any]]:
    """Saved pages (notes/policy/*.md, policy_list.json) -> [{id, title, chars, path}]."""
    pages: list[dict[str, Any]] = []
    if not policy_dir.exists():
        return pages
    listing: dict[str, dict] = {}
    lst = policy_dir / "policy_list.json"
    if lst.exists():
        try:
            data = json.loads(lst.read_text())
            items = data if isinstance(data, list) else data.get("pages") or data.get("items") or []
            for it in items:
                pid = _page_id(it, "page_id")
                if pid:
                    listing[pid] = it
        except ValueError:
            pass
    for f in sorted(policy_dir.glob("*.md")):
        meta = listing.get(f.stem, {})
        pages.append({"id": f.stem, "title": meta.get("title", ""),
                      "updated": meta.get("updated") or meta.get("last_updated") or "",
                      "chars": len(f.read_text()), "path": str(f)})
    return pages


def build_profile(order_id: str, view: Any, tools_doc: Any, observations: list[Observation],
                  policy_pages: list[dict[str, Any]] | None = None,
                  probe: ProbeReport | None = None, tools=None) -> WorldProfile:
    tools = tools if tools is not None else classify_all(tools_doc)
    names = {t.name for t in tools}
    vinfo = parse_view(view, names)
    notes = []
    for t in tools:
        if t.access == "unknown":
            notes.append(f"tool {t.name}: could not classify; never probed or used as a read")
        if t.confidence == "inferred":
            notes.append(f"tool {t.name}: read inferred from its description; check in review")
    if vinfo.timing.timezone.value == "unknown":
        notes.append("time zone not stated in view: ask the people; do not assume")
    if vinfo.timing.delivery_deadline_s.value == "unknown":
        notes.append("delivery deadline not stated in view: use the contract default (60 s)")
    prof = WorldProfile(
        order_id=order_id, built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        view=vinfo, tools=tools, schema_map=build_schema_map(observations, tools),
        policy_pages=policy_pages or [], probe=probe or ProbeReport(), notes=notes)
    events.log("profile.built", order_id=order_id, tools=len(tools),
               fields=len(prof.schema_map), personas=len(vinfo.personas),
               kinds=[k.name for k in vinfo.kinds])
    return prof


def review_markdown(p: WorldProfile) -> str:
    t = p.view.timing
    lines = [f"# World profile: {p.order_id}", "",
             f"Scenario `{p.view.scenario_id}` ({p.view.title}); built {p.built_at}.", "",
             "## Time", "",
             f"- clock origin {t.clock_origin}; run deadline {t.run_deadline_clock}; "
             f"phase {t.phase} ({t.phase_clock}); real limit {t.real_limit_s} s",
             f"- time zone: **{t.timezone.value}** ({t.timezone.source})",
             f"- delivery deadline: **{t.delivery_deadline_s.value}** ({t.delivery_deadline_s.source})",
             "", "## People", "", "| id | name | role | suggested questions |", "|---|---|---|---|"]
    for pe in p.view.personas:
        lines.append(f"| {pe.id} | {pe.name} | {pe.role} | {' / '.join(pe.suggested_questions)} |")
    lines += ["", "## Kinds named in the brief", "", "| kind | channel |", "|---|---|"]
    for k in p.view.kinds:
        lines.append(f"| `{k.name}` | {k.channel} |")
    lines += ["", "## Tools", "",
              "| tool | access | conf. | roles | money | irrev. | idem. | for | why |",
              "|---|---|---|---|---|---|---|---|---|"]
    for tl in p.tools:
        lines.append(f"| `{tl.name}` | {tl.access} | {tl.confidence} | {', '.join(tl.roles)} | "
                     f"{'yes' if tl.money else ''} | {'yes' if tl.irreversible else ''} | "
                     f"{tl.idempotency_arg or ''} | {'+'.join(tl.available_to)} | "
                     f"{'; '.join(tl.why)} |")
    lines += ["", "## Schema map", "", "| entity.path | type | concept | tool | examples |",
              "|---|---|---|---|---|"]
    for f in p.schema_map:
        ex = ", ".join(str(e) for e in f.examples)
        lines.append(f"| {f.entity}.{f.path} | {f.type} | {f.concept or ''} | {f.tool} | {ex} |")
    lines += ["", "## Probe", "", f"- calls {p.probe.calls}, {p.probe.seconds} s"]
    for s in p.probe.skipped:
        lines.append(f"- skipped `{s['tool']}`: {s['reason']}")
    for e in p.probe.errors:
        lines.append(f"- error `{e['tool']}`: {e['error']}")
    lines += ["", "## Notes", ""] + [f"- {n}" for n in p.notes]
    return "\n".join(lines) + "\n"


def write_profile(p: WorldProfile, out_dir: Path, tools_doc: Any | None = None) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "world_profile.json": p.model_dump_json(indent=2),
        "schema_map.json": json.dumps([f.model_dump() for f in p.schema_map], indent=2),
        "profile_review.md": review_markdown(p),
    }
    if tools_doc is not None:
        files["world_tools.json"] = json.dumps(tools_doc, indent=2)
    written = []
    for name, text in files.items():
        (out_dir / name).write_text(text if text.endswith("\n") else text + "\n")
        written.append(out_dir / name)
    return written


async def build_live(order_id: str, world: dict[str, Any], *, out_dir: Path | None = None,
                     seeds: dict[str, list[str]] | None = None, router: Any = None,
                     max_calls: int = 30, per_call_timeout_s: float = 10.0,
                     wall_s: float = 90.0) -> WorldProfile:
    """Live profile at the start of a new_product order (read-only, factory token):
    snapshot (tools/list + view) -> classify -> [model labeller] -> probe reads within the budget
    -> policy pages (same budget) -> profile written to notes/profiles/<order_id>/."""
    import time

    from harness import config
    from harness import world as worldmod
    from harness.factory.profile import labeller
    from harness.factory.profile.probe import probe_practice

    snap = await worldmod.snapshot(order_id, world)
    tools_doc = {k: snap.get(k) or [] for k in ("factory_tools", "app_tools")}
    tools = classify_all(tools_doc)
    if router is not None and labeller.enabled():
        tools = await labeller.label_unknown(tools, router)
    obs: list[Observation] = []
    probe = ProbeReport()
    pages: list[dict[str, Any]] = []
    out = out_dir or config.NOTES_DIR / "profiles" / order_id
    url, token = world.get("mcp_url"), world.get("factory_token")
    if config.world_url_ok(url) and token:
        t0 = time.monotonic()
        async with worldmod.WorldClient(url, token, label=f"{order_id}:profile") as w:
            async def call(tool: str, args: dict[str, Any]) -> Any:
                return await w.call(tool, args, deadline_s=per_call_timeout_s,
                                    attempt_timeout_s=per_call_timeout_s)
            obs, probe = await probe_practice(call, tools, seeds=seeds, max_calls=max_calls,
                                              per_call_timeout_s=per_call_timeout_s, wall_s=wall_s)
            pages = await _read_pages(call, tools, out / "policy", probe,
                                      max_calls=max_calls, deadline=t0 + wall_s)
    else:
        probe.skipped.append({"tool": "*", "reason": "world url not callable or no factory token"})
    prof = build_profile(order_id, snap.get("view"), tools_doc, obs, pages, probe, tools=tools)
    write_profile(prof, out, tools_doc)
    return prof


async def _read_pages(call, tools, pdir: Path, probe: ProbeReport, *, max_calls: int,
                      deadline: float, max_pages: int = 8) -> list[dict[str, Any]]:
    """policy.list -> policy.read per page id, counted against the probe budget."""
    import time
    lst = next((t for t in tools if "policy.list" in t.roles and "factory" in t.available_to), None)
    rd = next((t for t in tools if "policy.read" in t.roles and "factory" in t.available_to), None)
    if not lst or not rd or len(rd.required) > 1:
        return []

    def left() -> bool:
        if probe.calls >= max_calls or time.monotonic() >= deadline:
            probe.skipped.append({"tool": lst.name, "reason": "probe budget spent before pages"})
            return False
        return True
    pages: list[dict[str, Any]] = []
    if not left():
        return pages
    probe.calls += 1
    try:
        listing = await call(lst.name, {})
    except Exception as e:
        probe.errors.append({"tool": lst.name, "args": "{}", "error": str(e)[:200]})
        return pages
    items = listing if isinstance(listing, list) else \
        (listing or {}).get("pages") or (listing or {}).get("items") or []
    arg = rd.required[0] if rd.required else next(iter(rd.id_args), "id")
    pdir.mkdir(parents=True, exist_ok=True)
    for it in items[:max_pages]:
        pid = _page_id(it, arg)
        if not isinstance(pid, str) or not left():
            continue
        probe.calls += 1
        try:
            page = await call(rd.name, {arg: pid})
        except Exception as e:
            probe.errors.append({"tool": rd.name, "args": pid, "error": str(e)[:200]})
            continue
        text = page if isinstance(page, str) else json.dumps(page, indent=2)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in pid)
        (pdir / f"{safe}.md").write_text(text)
        pages.append({"id": pid, "title": it.get("title", "") if isinstance(it, dict) else "",
                      "chars": len(text), "path": str(pdir / f"{safe}.md")})
    return pages
