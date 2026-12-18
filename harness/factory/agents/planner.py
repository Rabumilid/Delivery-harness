"""Planner (deterministic, no model): one plan item per calc, one for the reply templates, one per
schedule-job handler; each item becomes an issue in the product repo (hidden plan-item marker).
Change order: an item whose inputs' hash is unchanged keeps its built code; only changed or new
items are rebuilt. plan/plan.json records items, hashes, statuses and issue numbers."""
from __future__ import annotations

import json
import re
from typing import Any

import yaml

from harness.factory.agents import common as C
from harness.factory.agents.common import Services
from harness.factory.orchestrator import StageCtx, StageResult
from harness.kernel.mold import Mold

NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,48}$")
STD_REPLY_VARS = {"cites"}
APPROVAL_VARS = {"amount", "name"}


def load_mold(repo_dir) -> Mold:
    return Mold.model_validate(yaml.safe_load((repo_dir / "mold.yaml").read_text()))


def template_needs(m: Mold) -> dict[str, dict[str, Any]]:
    """{template: {kind, used_by, cite, vars (allowed placeholders) | None = any}}."""
    base = set(m.param_defaults()) | set(m.derive)
    out: dict[str, dict[str, Any]] = {}

    def need(name: Any, kind: str, where: str, cite: list[str], extra: set[str] | None) -> None:
        if not isinstance(name, str) or not name:
            return
        n = out.setdefault(name, {"kind": kind, "used_by": [], "cite": [], "vars": set(base)})
        n["used_by"].append(where)
        n["cite"] = sorted(set(n["cite"]) | set(cite))
        if extra is None:
            n["vars"] = None
        elif n["vars"] is not None:
            n["vars"] |= extra

    def acts(items: list[dict[str, Any]], where: str, cite: list[str]) -> None:
        for a in items or []:
            if not isinstance(a, dict):
                continue
            if "reply" in a:
                need(a["reply"], "reply", where, cite, STD_REPLY_VARS | set((a.get("vars") or {}).keys()))
            elif "note" in a:
                need(a["note"], "note", where, cite, set())
    for r in m.rules:
        acts(r.then, r.id, r.cite)
        acts(r.on_unavailable, r.id, r.cite)
    if m.approvals:
        need(m.approvals.subject_template, "approval_subject", "approvals", m.approvals.cite, APPROVAL_VARS)
        need(m.approvals.hold_template, "approval_hold", "approvals", m.approvals.cite, APPROVAL_VARS)
        acts(m.approvals.on_reject, "approvals.on_reject", m.approvals.cite)
    if m.handoff.note_template:
        n = out.setdefault(m.handoff.note_template, {"kind": "handoff_note", "used_by": [], "cite": [],
                                                     "vars": {"reason"}})
        n["used_by"].append("handoff")
        n["vars"] = {"reason"}            # rendered with the reason only
    for j in m.schedule_jobs:
        for t in j.get("templates") or []:
            need(t, "job", f"job:{j.get('name')}", [], None)
    return out


def calc_rules(m: Mold) -> dict[str, list[str]]:
    """calc name -> ids of rules that use it (directly or through derive)."""
    derive_calcs: dict[str, set[str]] = {}
    for v, expr in m.derive.items():
        derive_calcs[v] = set(re.findall(r"'calc': '([^']+)'", repr(expr)))
    out: dict[str, list[str]] = {}
    for r in m.rules:
        text = repr(r.model_dump(by_alias=True))
        names = set(re.findall(r"'calc': '([^']+)'", text))
        for v in re.findall(r"'var': '([^']+)'", text):
            names |= derive_calcs.get(v, set())
        for n in names:
            out.setdefault(n, []).append(r.id)
    return out


def plan_items(m: Mold) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    users = calc_rules(m)
    for c in m.calcs:
        items.append({"id": f"calc:{c.name}", "kind": "calc", "name": c.name, "rules": users.get(c.name, []),
                      "hash": C.h(c.model_dump()), "title": f"Calc {c.name}: {C.clip(c.spec, 80)}"})
    needs = template_needs(m)
    items.append({"id": "templates", "kind": "templates", "name": "templates", "rules": [],
                  "hash": C.h({"needs": {k: {**v, "vars": sorted(v["vars"]) if v["vars"] is not None else None}
                                         for k, v in needs.items()},
                               "style": m.replies.style, "sign": m.replies.sign_off}),
                  "title": f"Reply templates ({len(needs)})"})
    for j in m.schedule_jobs:
        if j.get("handler"):
            items.append({"id": f"job:{j['handler']}", "kind": "job", "name": str(j["handler"]), "rules": [],
                          "hash": C.h(j), "title": f"Schedule job {j.get('name')} ({j.get('kind')})"})
    return items


def issue_body(m: Mold, it: dict[str, Any]) -> str:
    if it["kind"] == "calc":
        spec = next(c for c in m.calcs if c.name == it["name"]).model_dump()
    elif it["kind"] == "job":
        spec = next(j for j in m.schedule_jobs if j.get("handler") == it["name"])
    else:
        spec = {"templates": sorted(template_needs(m)), "style": m.replies.style, "sign_off": m.replies.sign_off}
    return (f"Plan item `{it['id']}` for mold {m.version}. Used by rules: {', '.join(it['rules']) or '-'}.\n\n"
            "```yaml\n" + yaml.safe_dump(spec, sort_keys=False)[:3000] + "```\n\n"
            "Written by the factory builder (pack/src, tests/); the gate runs the examiner's holdouts.")


def _built_file(repo_dir, it: dict[str, Any]):
    return {"calc": repo_dir / "pack" / "src" / f"calc_{it['name']}.py",
            "job": repo_dir / "pack" / "src" / f"job_{it['name']}.py",
            "templates": repo_dir / "pack" / "templates.yaml"}[it["kind"]]


async def run_planning(svc: Services, ctx: StageCtx) -> StageResult:
    repo = await C.product_repo(svc, ctx)
    m = load_mold(repo.path)
    bad = [c.name for c in m.calcs if not NAME_RE.match(c.name)] + \
        [str(j.get("handler")) for j in m.schedule_jobs if j.get("handler") and not NAME_RE.match(str(j["handler"]))]
    if bad:
        return StageResult("failed", note=f"names not usable as Python identifiers: {', '.join(bad[:5])}")
    pp = repo.path / "plan" / "plan.json"
    old = {i["id"]: i for i in (json.loads(pp.read_text()).get("items", []) if pp.exists() else [])}
    items = plan_items(m)
    slug = C.slug(ctx.product_id)
    for it in items:
        prev = old.get(it["id"])
        keep = prev and prev.get("hash") == it["hash"] and prev.get("status") in ("built", "unsupported") \
            and _built_file(repo.path, it).exists()
        it["status"] = prev["status"] if keep else "todo"
        it["issue"] = (prev or {}).get("issue")
        if it["issue"] is None:
            it["issue"] = await C.ensure_issue(svc, repo, f"{slug}:{it['id']}", it["title"], issue_body(m, it))
    plan = {"mold_version": m.version, "items": items,
            "removed": sorted(set(old) - {i["id"] for i in items})}
    C.write_json(pp, plan)
    todo = [i["id"] for i in items if i["status"] == "todo"]
    sha = await C.commit(svc, repo, ctx, "planning", body=f"{len(items)} items, {len(todo)} to build")
    return StageResult("ok", {"plan_path": str(pp), "todo": todo},
                       note=f"plan: {len(items)} items, {len(todo)} to build"
                            + (f", {len(items) - len(todo)} unchanged" if len(todo) < len(items) else ""),
                       commit_sha=sha)
