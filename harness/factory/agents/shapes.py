"""Generic shape helpers for model outputs (no domain words).

- result_skeletons: per read tool, a skeleton of what the tool really returns (from the profile's
  schema map), so the examiner copies the real nesting instead of guessing it from field names.
- conform_result: fixes a fixture result that is wrapped one level too deep or too shallow, by
  choosing the nesting whose leaf paths best match the tool's known paths (ties keep the original).
- normalise_expect: hand-off / ask are rule actions, not effects; expectations naming them become
  a status expectation instead of being dropped.
- coerce_mold_output: accepts a mold returned without its {"mold", "bind", "caps"} wrapper and
  list items written as flow-mapping strings ("{handoff: 'x'}").
"""
from __future__ import annotations

import json
import re
from typing import Any

import yaml

_PLACEHOLDER = {"int": 0, "int_cents": 0, "float": 0.0, "bool": False, "list": [], "collection": [{}]}
ACTION_WORDS = {"handoff", "hand_off", "ask", "ask_customer", "status", "money", "person"}


def known_paths(prof: Any, tool: str) -> set[str]:
    return {f.path for f in prof.schema_map if f.tool == tool}


def _set(root: dict[str, Any], segs: list[str], val: Any) -> None:
    node: Any = root
    for i, seg in enumerate(segs):
        last = i == len(segs) - 1
        if seg.endswith("[*]"):
            k = seg[:-3]
            lst = node.get(k)
            if not (isinstance(lst, list) and lst and isinstance(lst[0], dict)):
                lst = node[k] = [{}]
            if last:
                return
            node = lst[0]
        elif last:
            node.setdefault(seg, val)
        else:
            nxt = node.get(seg)
            if not isinstance(nxt, dict):
                nxt = node[seg] = {}
            node = nxt


def result_skeleton(prof: Any, tool: str) -> dict[str, Any]:
    root: dict[str, Any] = {}
    for f in sorted((f for f in prof.schema_map if f.tool == tool), key=lambda f: f.path.count(".")):
        if f.examples and not isinstance(f.examples[0], (dict, list)):
            ex = f.examples[0]
            val = ex[:40] if isinstance(ex, str) else ex
        else:
            val = _PLACEHOLDER.get(f.type, "...")
        _set(root, f.path.split("."), val)
    return root


def result_skeletons(prof: Any, tools: set[str]) -> str:
    rows = []
    for t in sorted(tools):
        sk = result_skeleton(prof, t)
        if sk:
            rows.append(f"{t} returns: {json.dumps(sk, separators=(',', ':'))[:900]}")
    return "\n".join(rows)


def leaf_paths(v: Any, pre: str = "") -> set[str]:
    out: set[str] = set()
    if isinstance(v, dict):
        if not v and pre:
            out.add(pre)
        for k, x in v.items():
            out |= leaf_paths(x, f"{pre}.{k}" if pre else str(k))
    elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
        out.add(f"{pre}[*]")
        for x in v[:3]:
            out |= leaf_paths(x, f"{pre}[*]")
    elif pre:
        out.add(pre)
    return out


def _score(v: Any, known: set[str]) -> int:
    return len(leaf_paths(v) & known)


def conform_result(result: Any, known: set[str]) -> tuple[Any, bool]:
    """(result, changed). Only dict results; picks the best of: as is, unwrapped 1-2 levels,
    wrapped under one known top-level key. Ties keep the original."""
    if not isinstance(result, dict) or not known:
        return result, False
    cands: list[Any] = []
    cur: Any = result
    for _ in range(2):
        if isinstance(cur, dict) and len(cur) == 1 and isinstance(next(iter(cur.values())), dict):
            cur = next(iter(cur.values()))
            cands.append(cur)
    tops = {p.split(".")[0].removesuffix("[*]") for p in known if "." in p}
    for k in sorted(tops):
        if k not in result:
            cands.append({k: result})
    best, best_s = result, _score(result, known)
    for c in cands:
        s = _score(c, known)
        if s > best_s:
            best, best_s = c, s
    return best, best is not result


def conform_fixtures(fixtures: dict[str, Any], prof: Any) -> int:
    """In place; returns how many results were re-nested."""
    n = 0
    for tool, rows in (fixtures or {}).items():
        known = known_paths(prof, tool)
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and "result" in row:
                row["result"], changed = conform_result(row["result"], known)
                n += changed
    return n


def normalise_expect(item: Any, effects: set[str], handoff_status: str) -> None:
    """In place on a raw scenario dict."""
    ex = item.get("expect") if isinstance(item, dict) else None
    if not isinstance(ex, dict) or not isinstance(ex.get("effects"), list):
        return
    keep, saw_handoff = [], False
    for e in ex["effects"]:
        name = e.get("effect") if isinstance(e, dict) else None
        if name not in effects and str(name).lower() in ACTION_WORDS:
            saw_handoff |= str(name).lower() in ("handoff", "hand_off", "person")
            continue
        keep.append(e)
    ex["effects"] = keep
    if saw_handoff and not ex.get("status"):
        ex["status"] = handoff_status
    if isinstance(ex.get("no_effects"), list):
        ex["no_effects"] = [n for n in ex["no_effects"] if n in effects or str(n).lower() not in ACTION_WORDS]


def _unflow(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _unflow(x) for k, x in v.items()}
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, str) and x.strip().startswith("{") and x.strip().endswith("}"):
                try:
                    p = yaml.safe_load(x)
                    x = p if isinstance(p, dict) else x
                except yaml.YAMLError:
                    pass
            out.append(_unflow(x))
        return out
    return v


OBJECT_SECTIONS = ("approvals", "handoff", "replies", "change_policy", "client")


def schema_issues(err: Any, limit: int = 12) -> list[str]:
    """Pydantic errors as short, located issues the model can fix one by one."""
    out = []
    for e in err.errors()[:limit]:
        loc = ".".join(str(x) for x in e.get("loc", ()))
        got = json.dumps(e.get("input"), default=str)[:60]
        out.append(f"schema: {loc}: {e.get('msg')} (got {got})")
    return out or [f"schema: {str(err)[:300]}"]


OPERATORS = ("days_between", "hours_between", "weekday", "local_time", "local_date", "cutoff", "len", "lit",
             "any", "all", "not")


def _operator_calls(v: Any) -> Any:
    """{"calc": "<built-in operator>", "args": X} -> {"<operator>": X} (models confuse the two)."""
    if isinstance(v, list):
        return [_operator_calls(x) for x in v]
    if not isinstance(v, dict):
        return v
    v = {k: _operator_calls(x) for k, x in v.items()}
    op = v.get("calc")
    if isinstance(op, str) and op in OPERATORS and set(v) <= {"calc", "args", "inputs"}:
        args = v.get("args", v.get("inputs"))
        if op in ("not", "len", "lit") and isinstance(args, list) and len(args) == 1:
            args = args[0]
        return {op: args}
    return v


def fix_near_names(m: dict[str, Any]) -> list[str]:
    """In place on a mold dict: a fact referenced but not defined, with exactly one defined fact
    name very close to it (a typo), is renamed everywhere. Returns warn: notes."""
    import difflib
    defined = [f.get("name") for f in m.get("facts") or [] if isinstance(f, dict) and f.get("name")]
    used: set[str] = set()

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if isinstance(v.get("fact"), str):
                used.add(v["fact"])
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk({k: m.get(k) for k in ("rules", "derive", "approvals")})
    notes: list[str] = []
    derived = set(m.get("derive") or {}) if isinstance(m.get("derive"), dict) else set()
    as_var = (used - set(defined)) & derived
    if as_var:                       # {"fact": <derived name>} -> {"var": <derived name>}
        def fix(v: Any) -> Any:
            if isinstance(v, dict):
                if set(v) == {"fact"} and v["fact"] in as_var:
                    return {"var": v["fact"]}
                return {k: fix(x) for k, x in v.items()}
            return [fix(x) for x in v] if isinstance(v, list) else v
        for k in ("rules", "derive", "approvals"):
            if k in m:
                m[k] = fix(m[k])
        notes += [f"warn: {n!r} is derived; referenced as var, not fact" for n in sorted(as_var)]
        used -= as_var
    ren = {}
    for name in sorted(used - set(defined)):
        close = difflib.get_close_matches(name, defined, n=2, cutoff=0.8)
        if len(close) == 1:
            ren[name] = close[0]
    if not ren:
        return notes

    def rename(v: Any) -> Any:
        if isinstance(v, dict):
            return {ren.get(k, k) if isinstance(k, str) else k: rename(x) for k, x in v.items()}
        if isinstance(v, list):
            return [rename(x) for x in v]
        return ren.get(v, v) if isinstance(v, str) else v
    for k in list(m):
        if k != "facts":
            m[k] = rename(m[k])
    return notes + [f"warn: renamed fact {a!r} -> {b!r} (typo)" for a, b in ren.items()]


def _rule_kinds_from_ids(m: dict[str, Any]) -> None:
    """A rule with kind "*" (or none) whose id starts with a known kind ("<kind>.<n>", "<kind>_x")
    was meant for that kind: "*" would also run it for every other kind and webhook."""
    known = [k.get("kind") for k in m.get("delivery_kinds") or [] if isinstance(k, dict)]
    known += [w.get("type") for w in m.get("webhooks") or [] if isinstance(w, dict)]
    known += [j.get("kind") for j in m.get("schedule_jobs") or [] if isinstance(j, dict)]
    known = sorted({k for k in known if isinstance(k, str) and k}, key=len, reverse=True)
    for r in m.get("rules") or []:
        if not isinstance(r, dict) or r.get("kind", "*") != "*" or not isinstance(r.get("id"), str):
            continue
        hit = next((k for k in known if r["id"].startswith(k) and r["id"][len(k):len(k) + 1] in (".", "_", "-")), None)
        if hit:
            r["kind"] = hit


def _actions(items: Any, reply_eff: str, status_eff: str, note_eff: str) -> Any:
    """{"effect": <reply effect>, "args": {"template": t, ...}} -> {"reply": t, "vars": {...}};
    {"effect": <status effect>, "args": {"status": v}} -> {"status": v};
    {"effect": <note effect>, "args": {"template": t}} -> {"note": t}. Other actions stay."""
    if not isinstance(items, list):
        return items
    out = []
    for a in items:
        if isinstance(a, dict) and isinstance(a.get("effect"), str) and isinstance(a.get("args"), dict) \
                and set(a) <= {"effect", "args"}:
            eff, args = a["effect"], dict(a["args"])
            if eff in (reply_eff, "reply") and isinstance(args.get("template"), str):
                t = args.pop("template")
                a = {"reply": t, **({"vars": args} if args else {})}
            elif eff in (note_eff, "note") and isinstance(args.get("template"), str) and len(args) == 1:
                a = {"note": args["template"]}
            elif eff in (status_eff, "status", "set_status") and set(args) == {"status"}:
                a = {"status": args["status"]}
        out.append(a)
    return out


_QID = re.compile(r"^[a-z][a-z0-9_-]*\.(s\d+|close|[a-z_]+\.\d+)$")     # interview question ids


def _rkinds(r: dict[str, Any]) -> list[str]:
    k = r.get("kind")
    return [k] if isinstance(k, str) else [str(x) for x in k] if isinstance(k, list) else []


def _kinds_to_jobs_and_webhooks(m: dict[str, Any]) -> None:
    """A schedule kind written as a delivery kind becomes a schedule job (its rules are dropped: a job
    is code the builder writes); an approval/webhook event written as a delivery kind is left to the
    kernel's approval handling (its rules are dropped, the webhook is declared)."""
    hooks = {w.get("type") for w in m.get("webhooks") or [] if isinstance(w, dict)}
    ap = m.get("approvals") if isinstance(m.get("approvals"), dict) else None
    rules = [r for r in m.get("rules") or [] if isinstance(r, dict)]
    keep: list[Any] = []
    for k in m.get("delivery_kinds") or []:
        name = str(k.get("kind") or "") if isinstance(k, dict) else ""
        mine = [r for r in rules if _rkinds(r) == [name]]
        if name.startswith("schedule."):
            jobs = m.setdefault("schedule_jobs", [])
            if not any(isinstance(j, dict) and j.get("kind") == name for j in jobs):
                eff = next((a.get("effect") for r in mine for a in r.get("then") or []
                            if isinstance(a, dict) and isinstance(a.get("effect"), str)), "")
                gather = []
                for g in k.get("gather") or []:
                    if isinstance(g, dict):
                        g = dict(g, args={a: ("$today" if v in ("$now", "now", "$today") and "date" in a else v)
                                          for a, v in (g.get("args") or {}).items()})
                        gather.append(g)
                short = name.split(".", 1)[1]
                jobs.append({"name": short, "kind": name, "handler": short,
                             "period": "week" if "week" in short else "day", "gather": gather, "effect": eff,
                             "content": "; ".join(str(r.get("summary") or json.dumps(r.get("then"))[:200])
                                                  for r in mine)[:600],
                             "source": "converted from a delivery kind"})
            rules = [r for r in rules if r not in mine]
            continue
        approvalish = "approv" in name and ("decid" in name or "decision" in name)
        if name and (name in hooks or (ap is not None and ap.get("decision_event") == name) or approvalish):
            rules = [r for r in rules if r not in mine]
            if name not in hooks:
                m.setdefault("webhooks", []).append(
                    {"type": name, "handler": "approval_decided" if "approv" in name else "record_only"})
            if ap is not None and not ap.get("decision_event") and "approv" in name:
                ap["decision_event"] = name
            continue
        keep.append(k)
    if "delivery_kinds" in m:
        m["delivery_kinds"] = keep
    rules = _drop_rules_for_jobs_and_hooks(m, rules)
    if "rules" in m:
        m["rules"] = rules


def _drop_rules_for_jobs_and_hooks(m: dict[str, Any], rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rules only run for delivery kinds: a rule for a schedule job (code the builder writes) or for a
    webhook the kernel handles itself never runs. Its text is kept as the job's content; it is dropped."""
    jobs = {j.get("kind"): j for j in m.get("schedule_jobs") or [] if isinstance(j, dict)}
    hooks = {w.get("type") for w in m.get("webhooks") or []
             if isinstance(w, dict) and not str(w.get("handler") or "").startswith("deliver:")}
    dkinds = {k.get("kind") for k in m.get("delivery_kinds") or [] if isinstance(k, dict)}
    out = []
    for r in rules:
        ks = _rkinds(r)
        dead = bool(ks) and all(k in jobs or (k in hooks and k not in dkinds) for k in ks)
        if not dead:
            out.append(r)
            continue
        for k in ks:
            j = jobs.get(k)
            if j is not None:
                note = str(r.get("summary") or json.dumps(r.get("then"))[:200])
                j["content"] = (str(j.get("content") or "") + "; " + note).strip("; ")[:600]
                if not j.get("effect"):
                    j["effect"] = next((a.get("effect") for a in r.get("then") or []
                                        if isinstance(a, dict) and isinstance(a.get("effect"), str)), "")
    return out


def _names_in(v: Any, key: str) -> set[str]:
    out: set[str] = set()
    if isinstance(v, dict):
        for k, x in v.items():
            if k == key and isinstance(x, str):
                out.add(x)
            else:
                out |= _names_in(x, key)
    elif isinstance(v, list):
        for x in v:
            out |= _names_in(x, key)
    return out


def _money_and_cites(m: dict[str, Any]) -> None:
    has_approvals = isinstance(m.get("approvals"), dict) and bool(m["approvals"].get("param"))
    for r in m.get("rules") or []:
        if not isinstance(r, dict):
            continue
        for a in r.get("then") or []:
            if isinstance(a, dict) and isinstance(a.get("money"), dict):     # {"money": {effect, calc}}
                inner = a.pop("money")
                a["money"] = inner.get("effect") or inner.get("name") or ""
                a.setdefault("calc", inner.get("calc"))
                if "approval" in inner:
                    a.setdefault("approval", inner["approval"])
            if isinstance(a, dict) and "money" in a and "approval" not in a and has_approvals:
                a["approval"] = True                     # safer: the approval limit applies
        if isinstance(r.get("cite"), list):
            r["cite"] = [c for c in r["cite"] if not _QID.match(str(c))]
    if isinstance(m.get("approvals"), dict) and isinstance(m["approvals"].get("cite"), list):
        m["approvals"]["cite"] = [c for c in m["approvals"]["cite"] if not _QID.match(str(c))]
    _approval_effect(m)


def _approval_effect(m: dict[str, Any]) -> None:
    """approvals.effect must be the effect that ASKS (role approval.*). A model often names the money
    effect there; when exactly one approval effect exists, point at it and mark it as moving no money."""
    ap, effs = m.get("approvals"), m.get("effects")
    if not (isinstance(ap, dict) and isinstance(effs, dict)):
        return
    asks = [n for n, e in effs.items() if isinstance(e, dict) and str(e.get("role", "")).startswith("approval.")]
    cur = effs.get(ap.get("effect")) if isinstance(ap.get("effect"), str) else None
    if len(asks) == 1 and not (isinstance(cur, dict) and str(cur.get("role", "")).startswith("approval.")):
        ap["effect"] = asks[0]
    for n in asks:
        if isinstance(effs[n], dict):
            effs[n]["money"] = False                      # asking moves no money
    _decision_event(m, ap)


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def _decision_event(m: dict[str, Any], ap: dict[str, Any]) -> None:
    """approvals.decision_event must name a declared webhook: match spelling variants
    (approval_decided ~ approval.decided) or declare it."""
    ev = ap.get("decision_event")
    if not isinstance(ev, str) or not ev:
        return
    hooks = [w for w in m.get("webhooks") or [] if isinstance(w, dict)]
    if any(w.get("type") == ev for w in hooks):
        return
    same = next((w for w in hooks if _norm(w.get("type")) == _norm(ev)), None)
    if same is not None:
        ap["decision_event"] = same["type"]
        return
    m.setdefault("webhooks", []).append({"type": ev, "handler": "approval_decided"})


def _drop_unused_keywordless_facts(m: dict[str, Any]) -> None:
    used = _names_in(m.get("rules"), "fact") | _names_in(m.get("derive"), "fact") | \
        _names_in(m.get("calcs"), "fact")
    out = []
    for f in m.get("facts") or []:
        kw = f.get("keywords") if isinstance(f, dict) else None
        words = [w for ws in (kw.values() if isinstance(kw, dict) else [kw]) for w in (ws or [])] \
            if kw else []
        if isinstance(f, dict) and f.get("type") in ("enum", "bool") and not words and f.get("name") not in used:
            continue
        out.append(f)
    if "facts" in m:
        m["facts"] = out


def _role_names_to_effects(m: dict[str, Any]) -> None:
    """hand-off / replies / approvals name an EFFECT; a model often writes the role ("message.note").
    When exactly one effect has that role, use its name."""
    effs = m["effects"] if isinstance(m.get("effects"), dict) else {}
    for n, e in effs.items():                        # "a.x,b.y" (several roles): the first one
        if isinstance(e, dict) and isinstance(e.get("role"), str) and "," in e["role"]:
            e["role"] = e["role"].split(",")[0].strip()
    by_role: dict[str, list[str]] = {}
    for n, e in effs.items():
        if isinstance(e, dict) and e.get("role"):
            by_role.setdefault(str(e["role"]), []).append(n)
    for sec, keys in (("handoff", ("note_effect", "status_effect")), ("replies", ("effect",)),
                      ("approvals", ("effect",))):
        d = m.get(sec)
        if not isinstance(d, dict):
            continue
        for k in keys:
            v = d.get(k)
            if isinstance(v, dict) and isinstance(v.get("role"), str):     # inline effect definition
                v = v["role"]
                d[k] = v
            if not isinstance(v, str) or v in effs:
                continue
            if len(by_role.get(v, [])) == 1:
                d[k] = by_role[v][0]
            elif "." in v and not by_role.get(v):                       # a role with no effect yet
                name = re.sub(r"[^a-z0-9_]", "_", v.lower())
                effs = m.setdefault("effects", effs) if isinstance(m.get("effects"), dict) else m.setdefault("effects", {})
                effs.setdefault(name, {"role": v, "money": False})
                by_role[v] = [name]
                d[k] = name


def _calc_inputs_and_sources(m: dict[str, Any]) -> None:
    """Calc inputs written as {name, type} objects become names. A rule or param without a source is
    marked as a default with a reason (visible in the mold and the review notes) instead of failing
    the whole section."""
    for c in m.get("calcs") or []:
        if isinstance(c, dict) and isinstance(c.get("inputs"), list):
            c["inputs"] = [str(i.get("name") or i.get("path") or i.get("id") or "") if isinstance(i, dict)
                           else i for i in c["inputs"]]
            c["inputs"] = [i for i in c["inputs"] if i != ""]
    seen: dict[str, Any] = {}
    rules = []
    for r in m.get("rules") or []:                  # duplicate rule ids: identical copies dropped,
        rid = str(r.get("id")) if isinstance(r, dict) else None   # different ones renamed (kept)
        if rid is not None and rid in seen:
            if seen[rid] == r:
                continue
            n = 2
            while f"{rid}_{n}" in seen:
                n += 1
            r = dict(r, id=f"{rid}_{n}")
            rid = r["id"]
        if rid is not None:
            seen[rid] = r
        rules.append(r)
    if "rules" in m and isinstance(m["rules"], list):
        m["rules"] = rules
    for sec in ("rules", "params"):
        for x in m.get(sec) or []:
            if isinstance(x, dict) and not str(x.get("source") or "").strip() and not x.get("default"):
                x["default"] = True
                x.setdefault("reason", "no source given by the mold writer: check against the answers")


def _nest_flat(b: Any) -> Any:
    """{"effect.arg": src} (flat dotted keys) -> {"effect": {"arg": src}}."""
    if not isinstance(b, dict):
        return b
    out: dict[str, Any] = {}
    for k, v in b.items():
        if isinstance(v, dict):
            out.setdefault(str(k), {}).update(v)
        elif isinstance(k, str) and "." in k:
            eff, arg = k.split(".", 1)
            out.setdefault(eff, {})[arg] = v
        else:
            out[str(k)] = v
    return out


_REF_PREFIX = {"snap": "path", "snapshot": "path", "fact": "fact", "facts": "fact", "param": "param",
               "params": "param", "p": "param", "var": "var", "derive": "var", "derived": "var"}


def _rule_arg_refs(m: dict[str, Any]) -> None:
    """Rule effect args written as "$snap.x" / "$fact.y" / "$payload.z" strings are operands, not
    literals: turn them into {path}/{fact}/{param}/{var}. "$bind.<effect>.<arg>", "$line.x" and any
    other "$..." the rule cannot resolve mean "use the manifest binding": drop the arg so the binding
    (or the critic, if there is none) decides. A literal "$..." would only be refused by the id guard."""
    facts = {f.get("name") for f in m.get("facts") or [] if isinstance(f, dict)}
    params = {p.get("name") for p in m.get("params") or [] if isinstance(p, dict)}
    derived = {x.get("name") for x in m.get("derive") or [] if isinstance(x, dict)} \
        if isinstance(m.get("derive"), list) else set((m.get("derive") or {}).keys())

    def conv(v: str) -> Any:
        body = v[1:]
        for pre in ("lit", "literal", "const", "value"):      # "$literal:x" / "$lit.x" = the literal x
            for sep in (":", "."):
                if body.startswith(pre + sep) and body[len(pre) + 1:]:
                    return {"lit": body[len(pre) + 1:]}
        head, _, rest = body.partition(".")
        if rest and head in _REF_PREFIX:
            return {_REF_PREFIX[head]: rest}
        if rest and head == "payload":
            return {"path": body}
        if not rest and body in facts:
            return {"fact": body}
        if not rest and body in params:
            return {"param": body}
        if not rest and body in derived:
            return {"var": body}
        return None

    for r in m.get("rules") or []:
        if not isinstance(r, dict):
            continue
        for a in r.get("then") or []:
            if not isinstance(a, dict) or "effect" not in a or not isinstance(a.get("args"), dict):
                continue
            for k, v in list(a["args"].items()):
                if isinstance(v, str) and v.startswith("$") and v != "$amount":
                    ref = conv(v)
                    if ref is None:
                        del a["args"][k]
                    else:
                        a["args"][k] = ref
            if not a["args"]:
                del a["args"]


def _bind_operands_to_rules(m: dict[str, Any], bind: dict[str, Any]) -> None:
    """A manifest binding can only read the world ($snap/$payload/...). A binding to a fact, param
    or derived value ("$fact.reason") is known only while the rules run, so it is moved into every
    rule action of that effect that does not pass the arg itself, and dropped from the binding."""
    probe = {"rules": [{"then": [{"effect": "_", "args": {}}]}],
             "facts": m.get("facts"), "params": m.get("params"), "derive": m.get("derive")}
    for eff, args in list(bind.items()):
        if not isinstance(args, dict):
            continue
        for a, v in list(args.items()):
            if not (isinstance(v, str) and v.startswith("$")):
                continue
            head = v[1:].partition(".")[0]
            if head in ("snap", "snapshot", "payload"):
                continue                       # a world read: the manifest can bind it
            probe["rules"][0]["then"][0]["args"] = {a: v}
            _rule_arg_refs(probe)
            ref = (probe["rules"][0]["then"][0].get("args") or {}).get(a)
            if not isinstance(ref, dict):
                continue
            for r in m.get("rules") or []:
                for act in (r.get("then") or []) if isinstance(r, dict) else []:
                    if isinstance(act, dict) and act.get("effect") == eff:
                        act.setdefault("args", {}).setdefault(a, dict(ref))
            del args[a]


def _merge_kinds(m: dict[str, Any]) -> None:
    """One delivery kind listed several times (e.g. once per entity it touches): the kernel keeps
    only the last, so merge them. The entity is read from the payload before anything is gathered,
    so the kept entity_key is the first one that is a payload path; gather steps and text paths
    are united."""
    kinds = m.get("delivery_kinds")
    if not isinstance(kinds, list):
        return
    out: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for k in kinds:
        if not isinstance(k, dict) or not k.get("kind"):
            continue
        name = k["kind"]
        if name not in out:
            out[name] = dict(k)
            order.append(name)
            continue
        cur = out[name]
        if not str(cur.get("entity_key") or "").startswith("payload.") and \
                str(k.get("entity_key") or "").startswith("payload."):
            cur["entity_key"], cur["entity"] = k["entity_key"], k.get("entity") or cur.get("entity", "")
        have = {g.get("as") for g in cur.get("gather") or [] if isinstance(g, dict)}
        cur["gather"] = list(cur.get("gather") or []) + [g for g in k.get("gather") or []
                                                         if isinstance(g, dict) and g.get("as") not in have]
        cur["text"] = list(dict.fromkeys(list(cur.get("text") or []) + list(k.get("text") or [])))
        if not cur.get("time") and k.get("time"):
            cur["time"] = k["time"]
    for name in order:
        ek = str(out[name].get("entity_key") or "")
        if ek and not ek.startswith("payload."):
            out[name]["entity_key"] = ""        # unreadable before gather: the kernel's default (payload.id)
    m["delivery_kinds"] = [out[n] for n in order] + [k for k in kinds if not (isinstance(k, dict) and k.get("kind"))]


def coerce_mold_output(d: Any) -> Any:
    """In place and idempotent. Returns d."""
    if not isinstance(d, dict):
        return d
    if isinstance(d.get("bind"), dict):
        d["bind"] = _nest_flat(d["bind"])
    if isinstance(d.get("mold"), dict):
        _calc_inputs_and_sources(d["mold"])
    if not isinstance(d.get("mold"), dict) and ("rules" in d or "version" in d):
        inner = dict(d)
        d.clear()
        d.update({"mold": inner, "bind": inner.pop("bind", {}) or {}, "caps": inner.pop("caps", {}) or {}})
    if isinstance(d.get("mold"), dict):
        m = d["mold"] = _operator_calls(_unflow(d["mold"]))
        for k in OBJECT_SECTIONS:      # "", [], false where an object (or nothing) is meant
            if k in m and m[k] in ("", [], False, "none", "null"):
                del m[k]
        _role_names_to_effects(m)
        _merge_kinds(m)
        _rule_arg_refs(m)
        if isinstance(d.get("bind"), dict):
            _bind_operands_to_rules(m, d["bind"])
        for k in OBJECT_SECTIONS:      # a one-item list where one object is meant
            if isinstance(m.get(k), list) and len(m[k]) == 1 and isinstance(m[k][0], dict):
                m[k] = m[k][0]
            if isinstance(m.get(k), dict):   # null fields -> schema defaults
                m[k] = {f: v for f, v in m[k].items() if v is not None}
        for k in ("replies", "handoff"):  # text fields given as false/0 ("no sign-off") -> ""
            if isinstance(m.get(k), dict):
                for f, v in list(m[k].items()):
                    if f != "sort_cites" and isinstance(v, (bool, int, float)):
                        m[k][f] = "" if v is False or v == 0 else str(v)
        for f in m.get("facts") or []:
            if not isinstance(f, dict):
                continue
            vals = f.get("values")
            if isinstance(vals, list) and vals and all(isinstance(v, bool) or str(v).lower() in ("true", "false")
                                                       for v in vals):
                f["type"] = "bool"                      # a yes/no "enum" is a bool fact
            if f.get("type") == "bool":
                f.pop("values", None)
            elif isinstance(vals, list):
                f["values"] = [v if isinstance(v, str) else str(v).lower() for v in vals]
            kw = f.get("keywords")
            if isinstance(kw, list) and kw and all(isinstance(x, list) for x in kw):   # [[...]] -> [...]
                f["keywords"] = [str(w) for x in kw for w in x]
            if isinstance(f.get("default"), dict):          # {"value", "reason"} -> flag + reason
                f["reason"] = f.get("reason") or str(f["default"].get("reason") or "")
                f["default"] = True
        for k in m.get("delivery_kinds") or []:            # text fields given as operands / lists
            if not isinstance(k, dict):
                continue
            for f in ("time", "entity", "entity_key"):
                if f in k and not isinstance(k[f], str):
                    k[f] = k[f]["path"] if isinstance(k[f], dict) and isinstance(k[f].get("path"), str) else ""
            if isinstance(k.get("text"), str):
                k["text"] = [k["text"]]
        _rule_kinds_from_ids(m)
        _kinds_to_jobs_and_webhooks(m)
        _money_and_cites(m)
        _drop_unused_keywordless_facts(m)
        rep = (m.get("replies") or {}).get("effect") or "reply" if isinstance(m.get("replies"), dict) else "reply"
        ho = m.get("handoff") if isinstance(m.get("handoff"), dict) else {}
        st, nt = ho.get("status_effect") or "set_status", ho.get("note_effect") or "note"
        for r in m.get("rules") or []:
            if isinstance(r, dict):
                for key in ("then", "on_unavailable"):
                    if key in r:
                        r[key] = _actions(r[key], rep, st, nt)
        if isinstance(m.get("approvals"), dict) and "on_reject" in m["approvals"]:
            m["approvals"]["on_reject"] = _actions(m["approvals"]["on_reject"], rep, st, nt)
        ap = m.get("approvals")
        if isinstance(ap, dict) and isinstance(ap.get("on_reject"), list):
            # a bare action word ("note", "handoff") becomes {word: <reason>}; anything else stays
            ap["on_reject"] = [{x: "approval rejected"} if isinstance(x, str) and x in ("handoff", "note")
                               else x for x in ap["on_reject"]]
    return d


def fix_kind_paths(m: dict[str, Any], fields: set[tuple[str, str]],
                   payload_fields: list[str] | None = None) -> list[str]:
    """Delivery kinds the mold writer left half-wired (rehearsal 20: every delivery rejected):
    - no entity_key -> "payload.<entity>_id" (the delivery convention; the safe pack uses it too);
    - a gather arg naming a record not gathered yet ("ticket.id" while gathering the ticket) -> the
      entity key when it asks for that record's id;
    - "$payload.<f>" where the payload carries only the entity id but an earlier gathered record has
      that field (per the profile) -> "<alias>.<f>".
    Returns warn: notes."""
    notes: list[str] = []
    for k in m.get("delivery_kinds") or []:
        if not isinstance(k, dict):
            continue
        ent = str(k.get("entity") or "")
        nested = {f"payload.{ent}.id", f"payload.{ent}.{ent}_id", f"$payload.{ent}.id"} if ent else set()
        if k.get("entity_key") in nested:          # deliveries carry flat ids: payload.<entity>_id
            notes.append(f"warn: kind {k.get('kind')}: entity_key {k['entity_key']} -> payload.{ent}_id")
            k["entity_key"] = f"payload.{ent}_id"
        for g in k.get("gather") or []:
            for a, src in list(((g or {}).get("args") or {}).items()) if isinstance(g, dict) else []:
                if isinstance(src, str) and src in nested:
                    g["args"][a] = f"$payload.{ent}_id"
        if ent and not k.get("entity_key"):
            k["entity_key"] = f"payload.{ent}_id"
            notes.append(f"warn: kind {k.get('kind')}: entity_key defaulted to payload.{ent}_id")
        key = str(k.get("entity_key") or "")
        key_field = key[len("payload."):] if key.startswith("payload.") else ""
        seen: dict[str, str] = {}                       # alias gathered so far -> entity
        for g in k.get("gather") or []:
            if not isinstance(g, dict):
                continue
            g_ent = str(g.get("role") or "").split(".", 1)[-1]
            alias = str(g.get("as") or g_ent)
            for a, src in list((g.get("args") or {}).items()):
                if not isinstance(src, str):
                    continue
                s = src[1:] if src.startswith("$") and "." in src else src
                head, _, field = s.partition(".")
                if not field:
                    continue
                if head == "payload":
                    if field == key_field:
                        continue
                    hits = [al for al, e in seen.items() if (e, field) in fields]
                    if len(hits) == 1:
                        g["args"][a] = f"{hits[0]}.{field}"
                        notes.append(f"warn: kind {k.get('kind')}: gather {alias}.{a} reads "
                                     f"{hits[0]}.{field} (not in the delivery payload)")
                elif head not in seen and head in (alias, ent) and key and \
                        field in ("id", f"{head}_id", key_field):
                    g["args"][a] = f"${key}"
                    notes.append(f"warn: kind {k.get('kind')}: gather {alias}.{a} reads ${key} "
                                 f"({head} is not gathered yet)")
            seen[alias] = g_ent
        # text / time read from the payload when the payload does not carry them (stated fields, or
        # the <entity>_id convention) but the entity's record does: read the record
        carried = set(payload_fields or []) or ({f"{ent}_id"} if ent else set())
        ent_alias = next((al for al, e in seen.items() if e == ent), "")
        def _rewire(path: Any) -> Any:
            if not isinstance(path, str):
                return path
            q = path[1:] if path.startswith("$") else path
            if q.startswith("payload."):
                f = q[len("payload."):]
                if f not in carried and ent_alias and (ent, f) in fields:
                    return f"{ent_alias}.{f}"
            return path
        if isinstance(k.get("text"), list):
            new_text = [_rewire(x) for x in k["text"]]
            if new_text != k["text"]:
                notes.append(f"warn: kind {k.get('kind')}: text read from {', '.join(map(str, new_text))}")
                k["text"] = new_text
        if k.get("time") and _rewire(k["time"]) != k["time"]:
            k["time"] = _rewire(k["time"])
            notes.append(f"warn: kind {k.get('kind')}: item time read from {k['time']}")
    return notes
