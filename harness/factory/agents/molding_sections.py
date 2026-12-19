"""Sectioned mold writing for a new product (two smaller model calls instead of one large one).

FRAME  = everything but rules/calcs: client, personas, delivery kinds + gathers, facts, params, derive,
         effects, approvals, hand-off, replies, webhooks, schedule jobs, change policy (+ bind, caps).
RULES  = rules + calcs written against the fixed frame (may add facts/params/derive it needs).

Each section: one call, deterministic validation (schema + critic, only the issues that section
owns), one repair pass with the located issues. When a section still fails:
- FRAME  -> the stage fails (no vocabulary, nothing to build): the orchestrator's safe fallback.
- RULES  -> the failing rules are dropped (if the rest is clean), else marked default rules: one
            catch-all hand-off per kind (default: true + reason). No money can move from a default.
- JOBS   -> the jobs are dropped (marked open question); an unhandled schedule kind then gets the
            kernel's "unknown kind" answer (logged, nothing done).
Answers that already hold a whole mold are accepted for either section (only that section is kept).
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Awaitable, Callable

import yaml

from harness import events

RULE_KEYS = ("rules", "calcs")
ADDABLE = ("facts", "params")            # lists the rules section may extend (by name)

FRAME_TASK = (
    "\nTHIS CALL: write the FRAME only: every mold key EXCEPT rules and calcs (those come in the next "
    'call). Output {"mold": {...frame...}, "bind": {...}, "caps": {...}}. Define every fact, param, '
    "derived value, effect, webhook and schedule job the rules will need. Facts come only from the "
    "customer's text (keywords for every value; include an intent enum when requests differ); schedule "
    "work goes in schedule_jobs, not delivery_kinds; approval decisions are handled by approvals + "
    "webhooks, not by a delivery kind.")
RULES_TASK = (
    "\nTHIS CALL: write the RULES and CALCS only, against the FRAME below (fixed: do not repeat it). "
    'Output {"rules": [...], "calcs": [...], "facts": [only NEW facts], "params": [only NEW params], '
    '"derive": {only NEW derived values}, "bind": {effect: {tool argument: source}} only for arguments '
    'still unbound, "caps": {money effect: snapshot path} only if missing}. Every kind in the frame needs '
    'rules ending in a catch-all; '
    "use only names defined in the frame or added here. When a kind's customer text can ask for "
    "different things, define (or reuse) an enum fact such as intent with keywords for each request type "
    "plus an 'other' value, and put {fact: intent, eq: <type>} in the when of every rule that changes "
    "something. A value read from a record (customer type, status, plan) is {path: alias.field}, never a fact.")


def _section(d: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    src = d.get("mold") if isinstance(d, dict) and isinstance(d.get("mold"), dict) else d
    out = {k: copy.deepcopy(src[k]) for k in keys if isinstance(src, dict) and k in src}
    for k in keys:                                  # bind/caps usually sit next to "mold"
        if k not in out and isinstance(d, dict) and k in d:
            out[k] = copy.deepcopy(d[k])
    return out


def frame_of(d: dict[str, Any]) -> dict[str, Any]:
    m = d.get("mold") if isinstance(d.get("mold"), dict) else d
    return {"mold": {k: copy.deepcopy(v) for k, v in m.items() if k not in RULE_KEYS},
            "bind": copy.deepcopy(d.get("bind") or {}), "caps": copy.deepcopy(d.get("caps") or {})}


def merge(frame: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(frame)
    m = out["mold"]
    m["rules"] = list(rules.get("rules") or [])
    m["calcs"] = list(rules.get("calcs") or [])
    for k in ADDABLE:
        new = {x.get("name"): x for x in rules.get(k) or [] if isinstance(x, dict) and x.get("name")}
        kept = []
        for x in m.get(k) or []:      # a frame fact without keywords may be redefined by the rules call
            if isinstance(x, dict) and k == "facts" and x.get("name") in new and not x.get("keywords"):
                continue
            kept.append(x)
        have = {x.get("name") for x in kept if isinstance(x, dict)}
        m[k] = kept + [x for n, x in new.items() if n not in have]
    if isinstance(rules.get("derive"), dict):
        m["derive"] = {**(m.get("derive") or {}), **{k: v for k, v in rules["derive"].items() if k not in (m.get("derive") or {})}}
    from harness.factory.agents.shapes import _nest_flat
    from harness.factory.agents.manifest_gen import _cap_path
    for k in ("bind", "caps"):                     # the rules call may bind args / give caps it needs
        add = rules.get(k)
        if not isinstance(add, dict) or not add:
            continue
        cur = _nest_flat(out.get(k) or {}) if k == "bind" else dict(out.get(k) or {})
        for name, v in (_nest_flat(add) if k == "bind" else add).items():
            if k == "bind" and isinstance(v, dict) and isinstance(cur.get(name), dict):
                cur[name] = {**cur[name], **v}
            elif k == "caps" and name in cur and _cap_path(cur[name]) and not _cap_path(v):
                continue                           # a cap without a snapshot path never replaces one with it
            else:
                cur[name] = v
        out[k] = cur
    return out


def placeholder_rules(m: dict[str, Any], reason: str) -> list[dict[str, Any]]:
    kinds = [k.get("kind") for k in m.get("delivery_kinds") or [] if isinstance(k, dict) and k.get("kind")]
    return [{"id": f"default_{str(k).replace('.', '_')}", "priority": 999, "kind": k,
             "then": [{"handoff": f"not automated in this version ({reason})"}], "cite": [],
             "summary": "handed to a person", "source": "default", "default": True, "reason": reason}
            for k in kinds]


def is_rules_issue(i: str) -> bool:
    words = ("rule", "calc", "template", "unreachable", "no rule handles", "var ", "fact ", "param ",
             "status ", "cites nothing")
    return any(w in i for w in words)


def is_arg_issue(i: str) -> bool:
    """An unbound tool argument: the rules section may still pass it ({effect, args}), so the frame
    does not fail on it; the full mold is checked again after the rules are written."""
    return "cannot bind required argument" in i or ("required argument" in i and "is not bound" in i) \
        or "needs caps." in i or "has no cap path" in i


def is_job_issue(i: str) -> bool:
    return "(schedule)" in i or i.startswith("schedule job")


Evaluate = Callable[[dict[str, Any]], tuple[Any, dict[str, Any], list[str]]]
Ask = Callable[[str, str], Awaitable[Any]]      # (system extra, user) -> parsed answer (raises on no answer)


def _blocking(issues: list[str]) -> list[str]:
    return [i for i in issues if not i.startswith("warn:")]


async def write_sectioned(ask: Ask, evaluate: Evaluate, user: str, log_ctx: dict[str, Any]
                          ) -> tuple[dict[str, Any] | None, Any, dict[str, Any], list[str], dict[str, Any]]:
    """Returns (data, mold, manifest, issues, report). data None = the frame failed."""
    report: dict[str, Any] = {"calls": 0, "frame_repaired": False, "rules_repaired": False,
                              "rules_default": None, "jobs_dropped": False}

    # ---- FRAME --------------------------------------------------------------------------------
    def frame_check(fr: dict[str, Any]) -> tuple[Any, dict[str, Any], list[str]]:
        probe = merge(fr, {"rules": placeholder_rules(fr["mold"], "probe")})
        mold, man, issues = evaluate(probe)
        return mold, man, [i for i in issues if (not is_rules_issue(i) or i.startswith("schema"))
                           and not is_arg_issue(i)]

    ans = await ask(FRAME_TASK, user)
    report["calls"] += 1
    frame = frame_of(ans)
    _, _, fi = frame_check(frame)
    if _blocking(fi):
        fix = (user + "\nYOUR FRAME:\n" + json.dumps(frame)[:16000] +
               "\nISSUES (fix all, keep everything else):\n- " + "\n- ".join(_blocking(fi)[:30]))
        try:
            ans2 = await ask(FRAME_TASK, fix)
            report["calls"] += 1
            f2 = frame_of(ans2)
            _, _, fi2 = frame_check(f2)
            if len(_blocking(fi2)) <= len(_blocking(fi)):
                frame, fi = f2, fi2
            report["frame_repaired"] = True
        except Exception as e:                      # no answer: keep the first frame's verdict
            events.log("molding.frame_repair_unavailable", **log_ctx, reason=str(e)[:200])
    frame_blocking = [i for i in _blocking(fi) if not is_job_issue(i)]
    if frame_blocking:
        return None, None, {}, fi, report
    if any(is_job_issue(i) for i in _blocking(fi)):          # jobs: drop, mark, continue
        frame["mold"]["schedule_jobs"] = []
        report["jobs_dropped"] = True
        frame["mold"].setdefault("open_questions", []).append(
            "schedule jobs could not be written correctly: dropped in this version")

    # ---- RULES (answers that hold a whole mold count: keep only rules/calcs/additions) ---------
    frame_yaml = yaml.safe_dump(frame["mold"], sort_keys=False, allow_unicode=True)[:14000]
    ruser = user + "\nFRAME (fixed):\n" + frame_yaml
    _, _, probe_issues = evaluate(merge(frame, {"rules": placeholder_rules(frame["mold"], "probe")}))
    unbound = sorted({i for i in probe_issues if "cannot bind required argument" in i or "needs caps." in i})
    if unbound:     # the rules pass them in {effect, args} (or bind / caps in this answer)
        ruser += "\nSTILL UNBOUND (pass them in rule actions, or give bind/caps):\n- " + "\n- ".join(unbound[:20])
    rules: dict[str, Any] = {}
    try:
        rules = _section(await ask(RULES_TASK, ruser), RULE_KEYS + ADDABLE + ("derive", "bind", "caps"))
        report["calls"] += 1
    except Exception as e:
        events.log("molding.rules_unavailable", **log_ctx, reason=str(e)[:200])
    data = merge(frame, rules)
    mold, man, issues = evaluate(data)
    if _blocking(issues) and rules:
        fix = (ruser + "\nYOUR RULES SECTION:\n" + json.dumps(rules)[:16000] +
               "\nISSUES (fix all, keep everything else; a name you use must be defined):\n- "
               + "\n- ".join(_blocking(issues)[:30]))
        try:
            r2 = _section(await ask(RULES_TASK, fix), RULE_KEYS + ADDABLE + ("derive", "bind", "caps"))
            report["calls"] += 1
            d2 = merge(frame, r2)
            m2, man2, i2 = evaluate(d2)
            if (mold is None and m2 is not None) or \
                    ((m2 is not None) == (mold is not None) and len(_blocking(i2)) <= len(_blocking(issues))):
                data, mold, man, issues, rules = d2, m2, man2, i2, r2
            report["rules_repaired"] = True
        except Exception as e:
            events.log("molding.rules_repair_unavailable", **log_ctx, reason=str(e)[:200])
    if _blocking(issues):
        # (a0) an effect the world tool cannot be wired for: its rules become marked hand-offs (same
        # conditions, so the case still goes to a person, not to a later rule) and the effect leaves
        # the table; everything else ships
        d0 = demote_unbindable(frame, rules, _blocking(issues))
        if d0 is not None:
            m0, man0, i0 = evaluate(d0[0])
            if m0 is not None and not _blocking(i0):
                data, mold, man, issues, rules = d0[0], m0, man0, i0 + d0[2], d0[1]
                report["rules_default"] = f"hand-off (unbindable effect): {d0[3]}"
    if _blocking(issues):
        # (a) drop the rules named in blocking issues, if what remains is clean
        names = {n for i in _blocking(issues) for n in re.findall(r"'([^']+)'", i)}
        bad = {r.get("id") for r in rules.get("rules") or [] if isinstance(r, dict)
               and (any(f"{r.get('id')}" in i for i in _blocking(issues))
                    or any(f'"{n}"' in json.dumps(r) for n in names))}
        if bad:
            kept = dict(rules, rules=[r for r in rules.get("rules") or [] if r.get("id") not in bad])
            d3 = merge(frame, kept)
            m3, man3, i3 = evaluate(d3)
            if m3 is None or _blocking(i3):        # a kind lost its catch-all: add the default one
                kept["rules"] = kept["rules"] + placeholder_rules(frame["mold"], "rules dropped by the critic")
                d3 = merge(frame, kept)
                m3, man3, i3 = evaluate(d3)
            if m3 is not None and not _blocking(i3):
                data, mold, man, issues = d3, m3, man3, i3 + [f"warn: rule {b} dropped (failed checks)" for b in sorted(bad)]
                report["rules_default"] = f"dropped {sorted(bad)}"
        # (b) marked default rules: one catch-all hand-off per kind
        if _blocking(issues):
            d4 = merge(frame, {"rules": placeholder_rules(frame["mold"], "rules failed validation"), "calcs": []})
            m4, man4, i4 = evaluate(d4)
            if m4 is not None and not _blocking(i4):
                events.log("molding.default_rules", **log_ctx, issues=_blocking(issues)[:10])
                data, mold, man, issues = d4, m4, man4, i4 + ["warn: every rule is a default hand-off "
                                                               "(the written rules failed validation)"]
                report["rules_default"] = "all"
    if report["jobs_dropped"]:
        issues = [("warn: " + i) if is_job_issue(i) and not i.startswith("warn:") else i for i in issues]
    return data, mold, man, issues, report


_EFFECT_ISSUE = re.compile(r"^(?:money )?effect (\S+?):? (?:cannot bind|required argument|needs caps|has no cap)")


def demote_unbindable(frame: dict[str, Any], rules: dict[str, Any], blocking: list[str]
                      ) -> tuple[dict[str, Any], dict[str, Any], list[str], list[str]] | None:
    """Effects named in unbound-argument / cap issues (never reply, note, status or approval effects):
    rules using them keep their id, kind, priority and conditions but hand off; the effect, its bind
    and caps leave the mold. Returns (data, rules, warn notes, demoted rule ids) or None."""
    fm = frame.get("mold") or {}
    structural = {str((fm.get("replies") or {}).get("effect") or ""),
                  str((fm.get("handoff") or {}).get("note_effect") or ""),
                  str((fm.get("handoff") or {}).get("status_effect") or ""),
                  str((fm.get("approvals") or {}).get("effect") or "")} - {""}
    bad = {m.group(1) for i in blocking if (m := _EFFECT_ISSUE.match(i))} - structural
    if not bad:
        return None
    f2 = copy.deepcopy(frame)
    r2 = copy.deepcopy(rules)
    for e in bad:
        for holder in (f2, r2, f2.get("mold") or {}, r2.get("mold") or {}):
            for key in ("effects", "bind", "caps"):
                if isinstance(holder.get(key), dict):
                    holder[key].pop(e, None)
    demoted: list[str] = []
    for r in r2.get("rules") or []:
        if not isinstance(r, dict):
            continue
        txt = json.dumps({k: r.get(k) for k in ("then", "on_unavailable")})
        hit = sorted(e for e in bad if f'"{e}"' in txt)
        if hit:
            r["then"] = [{"handoff": f"{r.get('summary') or r.get('id')}: not automated in this version "
                                     f"(cannot wire {', '.join(hit)})"}]
            r.pop("on_unavailable", None)
            demoted.append(str(r.get("id")))
    notes = [f"warn: default: effect {e} dropped (its world tool cannot be wired: an argument has no "
             f"source); rules using it hand off: {', '.join(demoted) or 'none'}" for e in sorted(bad)]
    return merge(f2, r2), r2, notes, demoted
