"""Mold writer: requirements + interview answers + policy pages + compact profile -> mold.yaml and
pack/manifest.yaml. New product: two sections (frame, then rules + calcs; molding_sections.py), each
validated by the deterministic critic with one repair pass; failing rules become marked defaults
(dropped, or one catch-all hand-off per kind); only a broken frame fails the stage.

Change order: the current mold + the change text -> the full updated mold (minor version bump,
stable rule ids, dated param versions); the planner then rebuilds only what changed."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from pydantic import ValidationError

from harness import events
from harness.factory.agents.shapes import coerce_mold_output, fix_kind_paths, fix_near_names, schema_issues
from harness.factory.agents import common as C
from harness.factory.agents.common import Services
from harness.factory.agents.critic import blocking, critique
from harness.factory.agents.manifest_gen import build_manifest
from harness.factory.agents.molding_sections import write_sectioned
from harness.factory.agents.spec import MOLD_SPEC
from harness.factory.orchestrator import StageCtx, StageResult
from harness.kernel.mold import Mold

MOLD_SYSTEM = (
    "You write the mold: the declarative source of truth for software that handles a client's work "
    "items. Use ONLY the roles, tool argument names, snapshot fields, persona ids and statuses given. "
    "Every rule/param/fact cites its source; invent nothing silently (gaps: default: true + reason).\n"
    + MOLD_SPEC +
    '\nOUTPUT keys: "mold": the mold object; "bind": {effect: {tool argument: source}} only for '
    "arguments the defaults cannot fill (defaults: entity id -> $entity, idempotency key -> $idem, "
    "money -> $amount, free text -> $body (approval reason -> $subject), status enum -> $status); "
    "sources are $entity $line $idem $now $snap.<alias>.<field> $payload.<field> or a literal; "
    '"caps": {money effect: snapshot path holding the most it may move, {line} = line id}.')

def _inherit_bind(root: Path, bind: Any, mold: Any) -> dict[str, Any]:
    """A change order keeps the live version's argument sources for effects it does not rebind
    (models rarely repeat the whole bind section)."""
    out: dict[str, Any] = {}
    try:
        man = yaml.safe_load((Path(root) / "pack" / "manifest.yaml").read_text()) or {}
    except Exception:
        man = {}
    effs = (mold or {}).get("effects") if isinstance(mold, dict) else None
    for name, b in (man.get("bindings") or {}).items():
        if isinstance(b, dict) and isinstance(b.get("args"), dict) and (not isinstance(effs, dict) or name in effs):
            out[name] = dict(b["args"])
    for name, args in (bind or {}).items() if isinstance(bind, dict) else []:
        if isinstance(args, dict):
            out.setdefault(str(name), {}).update(args)
        else:
            out[str(name)] = args
    return out


def _keep_answer(root: Path, section: str, data: Any) -> None:
    """Each raw mold-writer answer is kept in the product repo (requirements/mold_answers/) so a
    failed mold can be diagnosed without another paid call."""
    try:
        d = Path(root) / "requirements" / "mold_answers"
        d.mkdir(parents=True, exist_ok=True)
        n = len(list(d.glob(f"{section}-*.json"))) + 1
        (d / f"{section}-{n}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str))
    except Exception:                                   # diagnosis only: never fails the stage
        pass


CHANGE_RULES = (
    "\nCHANGE ORDER: return the FULL updated mold. Bump version minor (1.0.0 -> 1.1.0). Keep rule ids "
    "stable; add new ids for new rules. A changed number becomes a dated param version "
    "(versions: [{value, effective_from, source}]) unless the change says it applies to everything. "
    "Set change_policy.applies_by from the change text. Append a changelog entry "
    "{version, summary, source}.")


def _qa(log_path: str | None, limit: int = 9000) -> str:
    if not log_path or not Path(log_path).exists():
        return "(no interview)"
    rows, left = [], limit
    for line in Path(log_path).read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not r.get("a"):
            continue
        row = f"[{r['qid']}] Q: {C.clip(r['q'], 200)} A: {C.clip(r['a'], 700)}"
        rows.append(row)
        left -= len(row)
        if left <= 0:
            break
    return "\n".join(rows)


def _user_prompt(ctx: StageCtx, prof, base: Mold | None, repo_dir: Path) -> str:
    req = repo_dir / "requirements" / "requirements.md"
    parts = [f"CLIENT: {ctx.order.get('client_name') or prof.view.title}",
             f"ORDER: {C.clip(ctx.order.get('request_text') or '', 2500)}"]
    if base is None:
        parts += ["REQUIREMENTS:", C.clip(req.read_text() if req.exists() else "", 3500),
                  "INTERVIEW (qid = source id):", _qa(ctx.artifacts.get("conversations_path")),
                  "POLICY PAGES:", C.pages_compact(prof)]
    else:
        parts += ["CURRENT MOLD:", yaml.safe_dump(base.model_dump(by_alias=True, exclude_defaults=True),
                                                  sort_keys=False)]
    parts += ["KINDS OF WORK:", C.kinds_compact(prof), "TOOLS (name(arg*:type) access roles):",
              C.tools_compact(prof), "SNAPSHOT FIELDS (entity.path:type):", C.fields_compact(prof),
              "DELIVERY PAYLOAD FIELDS: " + (", ".join(prof.view.payload_fields) + " (entity_key must be "
                                             "payload.<one of these>; everything else comes from gathered records)"
                                             if prof.view.payload_fields else
                                             "not stated; by convention payload.<entity>_id only (entity_key "
                                             "payload.<entity>_id; text, times and all other fields come from "
                                             "gathered records)"),
              "PERSONAS:", C.personas_compact(prof),
              f"TIMEZONE: {prof.view.timing.timezone.value}"]
    return "\n".join(parts)


def _shape(d: Any) -> None:
    coerce_mold_output(d)
    if not isinstance(d, dict) or not isinstance(d.get("mold"), dict):
        raise ValueError('need {"mold": {...}, "bind": {...}, "caps": {...}}')
    if not isinstance(d["mold"].get("rules"), list) or not d["mold"]["rules"]:
        raise ValueError("mold has no rules")
    # other schema errors are not fatal here: they go to the repair pass as a precise list


def _validate_scalars(mold_dict: dict[str, Any], rounds: int = 3) -> Mold:
    """Validates; where the schema wants text and got a plain number/bool, writes it as text and
    retries (a model's 4 or true for "4" or "true" is not worth a paid repair call)."""
    for _ in range(rounds):
        try:
            return Mold.model_validate(mold_dict)
        except ValidationError as e:
            fixed = False
            for err in e.errors():
                if err.get("type") != "string_type" or not isinstance(err.get("input"), (bool, int, float)):
                    continue
                node: Any = mold_dict
                loc = list(err.get("loc") or ())
                try:
                    for k in loc[:-1]:
                        node = node[k]
                    v = node[loc[-1]]
                    node[loc[-1]] = str(v).lower() if isinstance(v, bool) else str(v)
                    fixed = True
                except (KeyError, IndexError, TypeError):
                    continue
            if not fixed:
                raise
    return Mold.model_validate(mold_dict)


def _declare_world_webhooks(d: dict[str, Any], prof: Any) -> None:
    """Webhooks the world says it sends are declared (approval decisions go to the approval handler,
    others are recorded) so a frame does not fail on a missing declaration."""
    m = d.get("mold")
    if not isinstance(m, dict):
        return
    hooks = m.setdefault("webhooks", []) if isinstance(m.get("webhooks", []), list) else None
    if hooks is None:
        return
    have = {w.get("type") for w in hooks if isinstance(w, dict)}
    for k in getattr(getattr(prof, "view", None), "kinds", []) or []:
        if getattr(k, "channel", "") == "webhook" and k.name not in have:
            approval = "approv" in k.name and isinstance(m.get("approvals"), dict)
            hooks.append({"type": k.name, "handler": "approval_decided" if approval else "record_only"})
            if approval and not m["approvals"].get("decision_event"):
                m["approvals"]["decision_event"] = k.name


def _evaluate(d: dict[str, Any], prof) -> tuple[Mold | None, dict[str, Any], list[str]]:
    coerce_mold_output(d)
    _declare_world_webhooks(d, prof)
    notes = fix_near_names(d["mold"]) if isinstance(d.get("mold"), dict) else []
    if isinstance(d.get("mold"), dict):
        notes += fix_kind_paths(d["mold"], {(f.entity, f.path) for f in getattr(prof, "schema_map", []) or []},
                                list(getattr(getattr(prof, "view", None), "payload_fields", []) or []))
    mold_dict = d.get("mold") or {}
    try:
        m0 = _validate_scalars(mold_dict)
        man, man_issues = build_manifest(m0, prof, d.get("bind") or {}, d.get("caps") or {})
    except ValidationError as e:
        return None, {}, schema_issues(e)
    except Exception as e:
        return None, {}, [f"schema: {type(e).__name__}: {str(e)[:300]}"]
    mold, issues = critique(mold_dict, prof, man, man_issues)
    return mold, man, notes + issues


REPAIR_PASSES = 2


def _frame_shape(d: Any) -> None:
    coerce_mold_output(d)
    if not isinstance(d, dict) or not isinstance(d.get("mold"), dict) or \
            not isinstance(d["mold"].get("delivery_kinds"), list) or not d["mold"]["delivery_kinds"]:
        raise ValueError('need {"mold": {... delivery_kinds: [...] ...}, "bind": {...}, "caps": {...}}')


def _rules_shape(d: Any) -> None:
    coerce_mold_output(d)
    m = d.get("mold") if isinstance(d, dict) else None
    if not isinstance(m, dict) or not isinstance(m.get("rules"), list) or not m["rules"]:
        raise ValueError('need {"rules": [...], "calcs": [...]}')


async def run_molding(svc: Services, ctx: StageCtx) -> StageResult:
    from harness.factory.models.router import StageFallback
    prof = C.load_profile(ctx)
    repo = await C.product_repo(svc, ctx)
    change = (ctx.order.get("kind") == "change")
    base: Mold | None = None
    if change:
        mp = repo.path / "mold.yaml"
        if mp.exists():
            base = Mold.model_validate(yaml.safe_load(mp.read_text()))
            ctx.artifacts["base_mold_version"] = base.version
        else:     # the first build never produced a mold: write a full mold that includes the change
            events.log("molding.change_without_mold", order_id=ctx.order_id)
            change = False
    system = MOLD_SYSTEM + (CHANGE_RULES if change else "")
    user = _user_prompt(ctx, prof, base, repo.path)
    if ctx.order.get("kind") == "change":
        user = f"CHANGE REQUEST: {C.clip(ctx.order.get('request_text') or '', 3000)}\n" + user
    report: dict[str, Any] = {}
    if not change:                                 # new product: two sections (frame, rules)
        used: list[str] = []

        async def ask(extra: str, text: str) -> Any:
            res = await C.model_json(svc, ctx, "mold_writer", MOLD_SYSTEM + extra, text,
                                     validate=_frame_shape if "FRAME only" in extra else _rules_shape)
            used.append(res.model_id)
            _keep_answer(repo.path, "frame" if "FRAME only" in extra else "rules", res.data)
            return res.data
        try:
            data, mold, man, issues, report = await write_sectioned(
                ask, lambda d: _evaluate(d, prof), user, {"order_id": ctx.order_id})
        except StageFallback as e:
            return StageResult("failed", note=f"mold writer unavailable: {e.reason}")
        if data is None:
            return StageResult("failed", {"critic_issues": blocking(issues)[:20]},
                               note="mold frame still has blocking issues after repair: "
                                    + "; ".join(blocking(issues)[:3]))
        model_used, repaired = (used[-1] if used else None), int(report.get("calls", 1)) - 1
        return await _finish(svc, ctx, repo, data, mold, man, issues, model_used, repaired, change, base, report)
    try:
        res = await C.model_json(svc, ctx, "mold_writer", system, user, validate=_shape)
    except StageFallback as e:
        return StageResult("failed", note=f"mold writer unavailable: {e.reason}")
    data, model_used = res.data, res.model_id
    _keep_answer(repo.path, "change" if change else "mold", data)
    if change and isinstance(data, dict):
        data["bind"] = _inherit_bind(repo.path, data.get("bind"), data.get("mold"))
    mold, man, issues = _evaluate(data, prof)
    repaired = 0
    while blocking(issues) and repaired < REPAIR_PASSES:   # repair passes with the critic's list
        repaired += 1
        fix = (user + "\nYOUR PREVIOUS OUTPUT:\n" + json.dumps(data)[:20000] +
               "\nCRITIC ISSUES (fix all, keep everything else; a fact you use must be defined in facts):\n- "
               + "\n- ".join(blocking(issues)[:40]))
        try:
            res2 = await C.model_json(svc, ctx, "mold_writer", system, fix, validate=_shape)
        except StageFallback as e:
            events.log("molding.repair_unavailable", order_id=ctx.order_id, reason=e.reason)
            break
        data2 = res2.data
        mold2, man2, issues2 = _evaluate(data2, prof)
        if (mold is None and mold2 is not None) or \
                ((mold2 is not None) == (mold is not None) and len(blocking(issues2)) <= len(blocking(issues))):
            data, mold, man, issues, model_used = data2, mold2, man2, issues2, res2.model_id
    return await _finish(svc, ctx, repo, data, mold, man, issues, model_used, repaired, change, base, report)


def _valid_zone(name: Any) -> str:
    from zoneinfo import ZoneInfo
    if not isinstance(name, str) or not name or name.lower() == "unknown":
        return ""
    try:
        ZoneInfo(name)
        return name
    except Exception:
        return ""


def _set_timezone(ctx: StageCtx, mold: Mold) -> None:
    """The client's zone for weekday / local-time / date rules: the world's own (profile) first,
    then what the mold writer put in client.timezone; an unknown zone stays "" (each time's offset)."""
    try:
        prof_tz = C.load_profile(ctx).timing.timezone.value
    except Exception:
        prof_tz = None
    zone = _valid_zone(prof_tz) or _valid_zone(mold.timezone) or _valid_zone((mold.client or {}).get("timezone"))
    if zone != mold.timezone:
        events.log("molding.timezone", order_id=ctx.order_id, zone=zone or "(each time's own offset)",
                   source="profile" if zone and zone == _valid_zone(prof_tz) else "mold")
    mold.timezone = zone


async def _finish(svc: Services, ctx: StageCtx, repo: Any, data: Any, mold: Mold | None, man: dict[str, Any],
                  issues: list[str], model_used: str | None, repaired: int, change: bool, base: Mold | None,
                  report: dict[str, Any]) -> StageResult:
    C.write_json(repo.path / "requirements" / "critic.json",
                 {"issues": issues, "repaired": repaired, "model": model_used, "sections": report})
    if mold is None or blocking(issues):
        return StageResult("failed", {"critic_issues": blocking(issues)[:20]},
                           note=f"mold still has {len(blocking(issues))} blocking issue(s) after repair: "
                                + "; ".join(blocking(issues)[:3]))
    _set_timezone(ctx, mold)
    if change and base is not None and mold.version == base.version:
        parts = (base.version.split(".") + ["0", "0"])[:3]
        mold.version = f"{parts[0]}.{int(parts[1]) + 1 if parts[1].isdigit() else 1}.0"
    out = mold.model_dump(by_alias=True, exclude_defaults=True)
    warns = [i for i in issues if i.startswith("warn:")]
    marked = [i for i in warns if i.startswith("warn: default:")]          # D79 marked defaults first
    out["open_questions"] = list(out.get("open_questions") or []) + \
        (marked + [i for i in warns if i not in marked])[:20]
    cc = None
    if change and base is not None:
        from harness.factory.agents.change_class import classify_change
        try:
            old_man = yaml.safe_load((repo.path / "pack" / "manifest.yaml").read_text()) or {}
        except Exception:
            old_man = {}
        cc = classify_change(base.model_dump(by_alias=True, exclude_defaults=True), out, old_man, man)
        C.write_json(repo.path / "requirements" / f"change-{mold.version}.json", cc)
        events.log("molding.change_class", order_id=ctx.order_id, version=mold.version, cls=cc["class"],
                   data_release=cc["data_release"], changed={k: v[:8] for k, v in cc["changed"].items()})
    C.write(repo.path / "mold.yaml", yaml.safe_dump(out, sort_keys=False, allow_unicode=True))
    C.write(repo.path / "pack" / "manifest.yaml", yaml.safe_dump(man, sort_keys=False))
    sha = await C.commit(svc, repo, ctx, "molding",
                         body=f"mold {mold.version}: {len(mold.rules)} rules, {len(mold.calcs)} calcs")
    return StageResult("ok", {"mold_version": mold.version, "mold_hash": C.h(out), "repo_dir": str(repo.path),
                              "commit_sha": sha or "",
                              **({"change_class": cc["class"], "data_release": cc["data_release"]} if cc else {})},
                       note=f"mold {mold.version}: {len(mold.rules)} rules, {len(mold.calcs)} calcs, "
                            f"{len(mold.schedule_jobs)} jobs" + (" (repaired)" if repaired else "")
                            + (f", default rules: {report['rules_default']}" if report.get("rules_default") else "")
                            + (", jobs dropped" if report.get("jobs_dropped") else "")
                            + (f", marked arg defaults: {len(marked)}" if marked else "")
                            + (f", change class {cc['class']}" + (" (data release)" if cc["data_release"] else "")
                               if cc else ""),
                       commit_sha=sha)
