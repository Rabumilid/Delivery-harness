"""Rule engine: evaluate a mold's declarative rules for one item and build a Plan.

DSL (no eval): conditions all / any / not, comparisons eq ne lt lte gt gte in not_in missing
present (or plain truthiness) over operands fact / path / param / var / calc / days_between /
len / lit, or literals. Rules are tried by (priority, order); the first match builds the plan
(`continue: true` adds its actions and keeps going). Errors, calc failures, money guards and
no-match all end in the mold's safe hand-off: no money moves.

Actions in `then` / `on_unavailable`:
  {handoff: "<reason>"}                       note (handoff template) + hand-off status
  {reply: <template>, vars: {name: operand}}  templated reply (+ sign-off)
  {note: <template>}                          internal note (no sign-off)
  {status: <value>}                           status effect; sets plan status
  {effect: <name>, line: operand, args: {k: operand}, each: operand}
  {money: <effect>, calc: <name>, approval: true}
      calc returns {lines: [{line, amount, name?, params?}], cite?, vars?}; amounts must be
      positive integer cents; above the approval limit -> request + deferred plan.
"""
from __future__ import annotations

import string
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any

from harness.kernel.calcs import CalcError
from harness.kernel.mold import Mold, RuleDef
from harness.kernel.plan import Effect, Plan, money


class RuleError(Exception):
    pass


class _Fmt(string.Formatter):
    def format_field(self, value: Any, spec: str) -> str:
        if spec == "money":
            if not isinstance(value, int) or isinstance(value, bool):
                raise RuleError(f"money format needs integer cents, got {value!r}")
            return money(value)
        return super().format_field(value, spec)


_FMT = _Fmt()


OPERANDS = ("fact", "path", "param", "var", "calc", "days_between", "hours_between", "weekday",
            "local_time", "local_date", "cutoff", "now", "len", "lit", "key")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _tz(name: str | None) -> Any:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:          # unknown zone name: keep each time's own offset
        return None


def _to_dt(v: Any, tz: Any = None) -> datetime | None:
    """An aware datetime from a datetime / ISO string (naive values take the mold's zone)."""
    if isinstance(v, datetime):
        d = v
    elif isinstance(v, str) and "T" in v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if d.tzinfo is None and tz is not None:
        d = d.replace(tzinfo=tz)
    return d.astimezone(tz) if tz is not None and d.tzinfo is not None else d


def _to_date(v: Any, tz: Any = None) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime) or (isinstance(v, str) and "T" in v):
        d = _to_dt(v, tz)
        return d.date() if d is not None else None
    if isinstance(v, date):
        return v
    if isinstance(v, str) and v:
        try:
            return date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def _ordered(left: Any, right: Any, tz: Any) -> tuple[Any, Any]:
    """Make a datetime comparable with an ISO string on the other side."""
    if isinstance(left, datetime) and isinstance(right, str):
        right = _to_dt(right, tz) or right
    elif isinstance(right, datetime) and isinstance(left, str):
        left = _to_dt(left, tz) or left
    return left, right


def get_path(obj: Any, path: str) -> Any:
    cur = obj
    if path.startswith("$") and "." in path:   # "$snap.x" / "$payload.x": a model-written source prefix
        path = path[1:]
    if path.startswith("snapshot."):
        path = "snap." + path[9:]
    if path.startswith("snap."):            # "snap.<alias>.<field>" = "<alias>.<field>"
        path = path[5:]
    if isinstance(obj, dict) and path in obj:          # a flat dotted key ({"a.b": 1})
        return obj[path]
    for part in path.replace("[", ".").replace("]", "").split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
        if cur is None:
            return None
    return cur


class Ctx:
    """Evaluation context for one item. Calcs see it through CalcView (no customer text)."""

    def __init__(self, mold: Mold, calcs: Any, facts: dict[str, Any], snapshot: dict[str, Any],
                 params: dict[str, Any], now: datetime):
        self.mold, self.calcs = mold, calcs
        self.facts, self.snapshot, self.params, self.now = facts, snapshot, params, now
        self._vars: dict[str, Any] = {}
        self._calc_memo: dict[str, Any] = {}
        self._evaluating: set[str] = set()
        self.cites: list[str] = []           # cites contributed by calcs used in actions
        self.tz = _tz(getattr(mold, "timezone", "") or "")   # client's zone: weekday / local time / dates

    # operands -------------------------------------------------------------------------------
    def var(self, name: str) -> Any:
        if name not in self._vars:
            if name not in self.mold.derive:
                raise RuleError(f"var {name!r} not derived")
            if name in self._evaluating:
                raise RuleError(f"var {name!r} depends on itself")
            self._evaluating.add(name)
            try:
                self._vars[name] = self.value(self.mold.derive[name])
            finally:
                self._evaluating.discard(name)
        return self._vars[name]

    def calc(self, name: str) -> Any:
        if name not in self._calc_memo:
            self._calc_memo[name] = self.calcs.call(name, CalcView(self))
        return self._calc_memo[name]

    def value(self, e: Any) -> Any:
        if isinstance(e, dict):
            if any(k in e for k in ("all", "any", "not")) or any(op in e for op in
                                                                 ("eq", "ne", "lt", "lte", "gt",
                                                                  "gte", "in", "not_in",
                                                                  "missing", "present")):
                return self.cond(e)
            if "fact" in e:
                return self.facts.get(e["fact"])
            if "path" in e:
                return get_path(self.snapshot, e["path"])
            if "param" in e:
                if e["param"] not in self.params:
                    raise RuleError(f"param {e['param']!r} has no value")
                v = self.params[e["param"]]
                if "key" in e:                      # a param per type, e.g. {param: limit, key: {path: c.tier}}
                    k = self.value(e["key"]) if isinstance(e["key"], dict) else e["key"]
                    if not isinstance(v, dict):
                        raise RuleError(f"param {e['param']!r} is not keyed")
                    return v.get(k, v.get("default"))
                return v
            if "var" in e:
                return self.var(e["var"])
            if "calc" in e:
                v = self.calc(e["calc"])
                return v.get(e["key"]) if "key" in e and isinstance(v, dict) else v
            if "days_between" in e:
                a, b = (self.value(x) for x in e["days_between"])
                da, db = _to_date(a, self.tz), _to_date(b, self.tz)
                return None if da is None or db is None else (db - da).days
            if "hours_between" in e:
                a, b = (_to_dt(self.value(x), self.tz) for x in e["hours_between"])
                return None if a is None or b is None else round((b - a).total_seconds() / 3600, 4)
            if "weekday" in e:                      # "mon".."sun" in the client's zone
                d = _to_dt(self.value(e["weekday"]), self.tz)
                dd = d.date() if d is not None else _to_date(self.value(e["weekday"]), self.tz)
                return None if dd is None else WEEKDAYS[dd.weekday()]
            if "local_time" in e:                   # "HH:MM" in the client's zone (compare as text)
                d = _to_dt(self.value(e["local_time"]), self.tz)
                return None if d is None else d.strftime("%H:%M")
            if "local_date" in e:                   # "YYYY-MM-DD" in the client's zone
                dd = _to_date(self.value(e["local_date"]), self.tz)
                return None if dd is None else dd.isoformat()
            if "cutoff" in e:                       # {cutoff: {date: op, days_before: op, at: "HH:MM"}}
                spec = e["cutoff"] if isinstance(e["cutoff"], dict) else {}
                dd = _to_date(self.value(spec.get("date")), self.tz)
                n = self.value(spec.get("days_before", 0)) or 0
                at = spec.get("at") or "23:59"
                if isinstance(at, dict):                  # {param: x} / {path: ..}: an operand
                    at = self.value(at) or "23:59"
                hh, _, mm = str(at).partition(":")
                if dd is None or not isinstance(n, int):
                    return None
                day = dd - timedelta(days=n)
                try:
                    return datetime(day.year, day.month, day.day, int(hh), int(mm or 0),
                                    tzinfo=self.tz or (self.now.tzinfo if self.now else None))
                except ValueError as err:
                    raise RuleError(f"bad cutoff time {spec.get('at')!r}") from err
            if "now" in e:
                return self.now
            if "len" in e:
                v = self.value(e["len"])
                return len(v) if v is not None else 0
            if "lit" in e:
                return e["lit"]
            raise RuleError(f"unknown operand {sorted(e)}")
        if e == "now":
            return self.now
        return e

    # conditions -----------------------------------------------------------------------------
    def cond(self, c: Any) -> bool:
        if c is None or c == {} or c == []:
            return True                        # an empty condition always matches (catch-all)
        if isinstance(c, bool):
            return c
        if not isinstance(c, dict):
            raise RuleError(f"bad condition {c!r}")
        if "all" in c:
            return all(self.cond(x) for x in c["all"])
        if "any" in c:
            return any(self.cond(x) for x in c["any"])
        if "not" in c:
            return not self.cond(c["not"])
        operand = {k: v for k, v in c.items() if k in OPERANDS}
        if not operand:
            raise RuleError(f"condition without operand {sorted(c)}")
        left = self.value(operand)
        for op in ("eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "missing", "present"):
            if op not in c:
                continue
            if op == "missing":
                return (left is None) == bool(c[op])
            if op == "present":
                return (left is not None) == bool(c[op])
            right = self.value(c[op])
            if op == "eq":
                return left == right
            if op == "ne":
                return left != right
            if op == "in":
                return left in (right or [])
            if op == "not_in":
                return left not in (right or [])
            if left is None or right is None:
                return False  # an unknown value never satisfies an ordering
            left, right = _ordered(left, right, self.tz)
            return {"lt": left < right, "lte": left <= right, "gt": left > right,
                    "gte": left >= right}[op]
        return bool(left)


class CalcView:
    """What a calc may read: facts (typed, no free text), snapshot paths, params, vars, now."""

    def __init__(self, ctx: Ctx):
        self._c = ctx
        self.now = ctx.now

    def fact(self, name: str) -> Any:
        if name not in self._c.facts and "." in name:     # a record field asked for as a fact
            return get_path(self._c.snapshot, name)
        return self._c.facts.get(name)

    def path(self, p: str) -> Any:
        return get_path(self._c.snapshot, p)

    def param(self, name: str) -> Any:
        return self._c.params.get(name)

    def var(self, name: str) -> Any:
        return self._c.var(name)

    def calc(self, name: str) -> Any:
        return self._c.calc(name)


# ------------------------------------------------------------------ plan building

@dataclass
class _Built:
    effects: list[Effect]
    status: str | None
    money_items: list[tuple[dict, Effect]]   # (calc line item, money effect) for approval checks
    handoff_reason: str | None = None


class Engine:
    def __init__(self, mold: Mold, calcs: Any, templates: dict[str, str]):
        self.mold, self.calcs, self.templates = mold, calcs, templates

    # rendering ------------------------------------------------------------------------------
    def render(self, ctx: Ctx, name: str, local: dict[str, Any], sign: bool = True) -> str:
        if name not in self.templates:
            raise RuleError(f"template {name!r} not defined")

        class Look(dict):
            def __missing__(_self, key: str) -> Any:
                if key in self.mold.derive:
                    return ctx.var(key)
                if key in ctx.params:
                    return ctx.params[key]
                if key in ctx.snapshot:
                    return ctx.snapshot[key]
                raise RuleError(f"template {name!r}: no value for {{{key}}}")
        text = _FMT.vformat(self.templates[name], (), Look(local)).strip()
        so = self.mold.replies.sign_off
        return f"{text}\n\n{so}" if sign and so else text

    def _eff(self, name: str, line: str = "-", params: dict | None = None) -> Effect:
        role = self.mold.effects[name].role if name in self.mold.effects else ""
        return Effect(name, line or "-", dict(params or {}), role)

    def _status(self, value: str) -> Effect:
        return self._eff(self.mold.handoff.status_effect, params={"status": value})

    # actions --------------------------------------------------------------------------------
    def build(self, ctx: Ctx, actions: list[dict], local: dict[str, Any]) -> _Built:
        out = _Built([], None, [])
        for a in actions:
            if "handoff" in a:
                out.handoff_reason = _FMT.vformat(str(a["handoff"]), (), _Safe(local, ctx, self))
                continue
            if "reply" in a:
                lv = dict(local)
                for k, v in (a.get("vars") or {}).items():
                    lv[k] = ctx.value(v)
                    self._collect_cites(ctx, v)
                rule_cites = local.get("__rule_cites", [])
                lv.setdefault("rule_cites", ", ".join(self._cites(rule_cites)))
                lv.setdefault("cites", ", ".join(self._cites(rule_cites, ctx.cites)))
                out.effects.append(self._eff(self.mold.replies.effect,
                                             params={"body": self.render(ctx, a["reply"], lv)}))
            elif "note" in a:
                out.effects.append(self._eff(self.mold.handoff.note_effect, params={
                    "body": self.render(ctx, a["note"], local, sign=False)}))
            elif "status" in a:
                if self.mold.handoff.status_effect:          # "" = the world has no status tool we can use
                    out.effects.append(self._status(a["status"]))
                out.status = a["status"]
            elif "money" in a:
                res = ctx.calc(a["calc"])
                self._collect_cites(ctx, {"calc": a["calc"]})
                if isinstance(res, int) and not isinstance(res, bool):    # one amount for the whole case
                    res = {"lines": [{"line": "-", "amount": res}]}
                elif isinstance(res, dict) and "lines" not in res and "amount" in res:
                    res["lines"] = [{"line": str(res.get("line") or "-"), "amount": res["amount"],
                                     **({"params": res["params"]} if res.get("params") else {})}]
                    res.setdefault("total", res["amount"])          # same object: later refs see it
                items = (res or {}).get("lines") if isinstance(res, dict) else None
                if not items:
                    raise RuleError(f"money calc {a['calc']!r} returned no lines")
                for it in items:
                    amt = it.get("amount")
                    if not isinstance(amt, int) or isinstance(amt, bool) or amt <= 0:
                        raise _Guard("computed amount is zero or negative")
                    e = self._eff(a["money"], str(it["line"]), {"amount": amt, **(it.get("params") or {})})
                    out.effects.append(e)
                    if a.get("approval"):
                        out.money_items.append((it, e))
            elif "effect" in a:
                args = {k: ctx.value(v) for k, v in (a.get("args") or {}).items()}
                if "each" in a:
                    for it in ctx.value(a["each"]) or []:
                        out.effects.append(self._eff(a["effect"], str(it.get("line", "-")), args))
                    self._collect_cites(ctx, a["each"])
                else:
                    line = ctx.value(a["line"]) if "line" in a else "-"
                    out.effects.append(self._eff(a["effect"], str(line), args))
            else:
                raise RuleError(f"unknown action {sorted(a)}")
        return out

    def _collect_cites(self, ctx: Ctx, operand: Any) -> None:
        if isinstance(operand, dict) and "calc" in operand:
            res = ctx.calc(operand["calc"])
            if isinstance(res, dict):
                for c in res.get("cite") or []:
                    if c not in ctx.cites:
                        ctx.cites.append(c)

    def _cites(self, *lists: list[str]) -> list[str]:
        out: list[str] = []
        for lst in lists:
            for c in lst:
                if c not in out:
                    out.append(c)
        if self.mold.replies.sort_cites:
            def key(c: str) -> tuple:
                digits = "".join(ch for ch in c if ch.isdigit())
                return (c.rstrip("0123456789"), int(digits) if digits else 0, c)
            out.sort(key=key)
        return out

    def handoff_plan(self, ctx: Ctx | None, reason: str, cites: list[str], version: str,
                     rule_id: str = "") -> Plan:
        h = self.mold.handoff
        if h.note_template and h.note_template in self.templates:
            note = _FMT.vformat(self.templates[h.note_template], (), {"reason": reason}).strip()
        else:
            note = f"Handed to a person: {reason}. No money moved."
        effs = [self._eff(h.note_effect, params={"body": note})]
        if h.status_effect:
            effs.append(self._status(h.status))
        return Plan("handled", h.status, effs,
                    self._cites(cites), f"{h.status}: {reason}", policy_version=version,
                    rule_id=rule_id)

    # decide ---------------------------------------------------------------------------------
    def decide(self, kind: str, facts: dict[str, Any], snapshot: dict[str, Any],
               params: dict[str, Any], now: datetime, policy_version: str = "v1") -> Plan:
        ctx = Ctx(self.mold, self.calcs, facts, snapshot, params, now)
        pre: list[dict] = []
        pre_cites: list[str] = []
        for rule in self.mold.rules_for(kind):
            try:
                if not ctx.cond(rule.when):
                    continue
                if rule.continue_:
                    pre += rule.then
                    pre_cites += rule.cite
                    continue
                return self._plan(ctx, rule, pre + rule.then, pre_cites + rule.cite,
                                  policy_version)
            except _Guard as g:
                return self.handoff_plan(ctx, str(g), self._cites(rule.cite, ctx.cites),
                                         policy_version, rule.id)
            except (RuleError, CalcError, KeyError, TypeError, ValueError) as e:
                return self.handoff_plan(ctx, f"could not apply rule {rule.id} "
                                         f"({type(e).__name__}: {str(e)[:160]})", [],
                                         policy_version, rule.id)
        return self.handoff_plan(ctx, f"no rule matched kind {kind!r}", [], policy_version)

    def _plan(self, ctx: Ctx, rule: RuleDef, actions: list[dict], cites: list[str],
              version: str) -> Plan:
        local = {"__rule_cites": cites}
        b = self.build(ctx, actions, local)
        if b.handoff_reason is not None:
            plan = self.handoff_plan(ctx, b.handoff_reason, self._cites(cites, ctx.cites),
                                     version, rule.id)
            # the rule's own words survive a hand-off: its note replaces the generic one, its reply
            # goes out; nothing else (no money, no other world change) runs on a hand-off
            note_eff, reply_eff = self.mold.handoff.note_effect, self.mold.replies.effect
            notes = [e for e in b.effects if e.action == note_eff and e.params.get("body")]
            replies = [e for e in b.effects if e.action == reply_eff and reply_eff != note_eff]
            if notes:
                plan.effects = notes[:1] + [e for e in plan.effects if e.action != note_eff]
            plan.effects += replies[:1]
            return plan
        main_cites = list(ctx.cites)   # the fallback branch does not add to the plan's cites
        fallback: list[Effect] = []
        if rule.on_unavailable:
            fb = self.build(ctx, rule.on_unavailable, local)
            fallback = fb.effects
            over = self._over_limit(ctx, fb.money_items)
            if over:
                it, e = over[0]
                fallback = [self._approval_request(ctx, it, e)] + fallback
        all_cites = self._cites(cites, main_cites)
        summary = self._summary(ctx, rule, all_cites, b.effects)
        over = self._over_limit(ctx, b.money_items)
        if len(over) > (self.mold.approvals.max_lines_above if self.mold.approvals else 0):
            return self.handoff_plan(ctx, "more than one line needs approval", all_cites, version,
                                     rule.id)
        if over:
            it, e = over[0]
            ap = self.mold.approvals
            assert ap is not None
            lv = {"amount": e.params["amount"], "name": it.get("name", e.line_id)}
            hold = self._eff(self.mold.replies.effect,
                             params={"body": self.render(ctx, ap.hold_template, lv)})
            on_reject = self.build(ctx, ap.on_reject, lv).effects
            cites2 = self._cites(all_cites, ap.cite)
            return Plan("deferred", "waiting", [self._approval_request(ctx, it, e), hold], cites2,
                        f"approval requested for {money(e.params['amount'])} ({rule.id}); "
                        f"limit {money(ctx.params[ap.param])}",
                        after_approval=b.effects, on_reject=on_reject, fallback=fallback,
                        policy_version=version, rule_id=rule.id)
        return Plan("handled", b.status or "solved", b.effects, all_cites, summary,
                    fallback=fallback, policy_version=version, rule_id=rule.id)

    def _summary(self, ctx: Ctx, rule: RuleDef, cites: list[str],
                 effects: list[Effect] | None = None) -> str:
        """Rule summary template. Placeholders: {cites}, {money_action}, {money_total:money}
        (sum of the plan's money effects, integer cents) plus derive vars, params, snapshot.
        A money plan without a template gets "<action> <$total> (<cites>)": never raw cents."""
        moneys = [e for e in (effects or []) if isinstance(e.params.get("amount"), int)
                  and not isinstance(e.params.get("amount"), bool) and e.action != "request_approval"]
        local: dict[str, Any] = {"cites": ", ".join(cites)}
        if moneys:
            local["money_action"] = moneys[0].action
            local["money_total"] = sum(e.params["amount"] for e in moneys)
        tpl = rule.summary or ("{money_action} {money_total:money} ({cites})" if moneys
                               else f"{rule.id} ({{cites}})")
        try:
            return _FMT.vformat(tpl, (), _Safe(local, ctx, self))
        except Exception:
            return rule.summary or f"{rule.id} ({', '.join(cites)})"

    def _over_limit(self, ctx: Ctx, items: list[tuple[dict, Effect]]) -> list[tuple[dict, Effect]]:
        ap = self.mold.approvals
        if not ap or not items:
            return []
        limit = ctx.params.get(ap.param)
        if not isinstance(limit, int):
            raise _Guard(f"approval limit {ap.param!r} is not integer cents")
        if ap.comparison == "at_or_above":
            return [(it, e) for it, e in items if e.params["amount"] >= limit]
        return [(it, e) for it, e in items if e.params["amount"] > limit]

    def _approval_request(self, ctx: Ctx, it: dict, e: Effect) -> Effect:
        ap = self.mold.approvals
        assert ap is not None
        lv = {"amount": e.params["amount"], "name": it.get("name", e.line_id)}
        subject = self.render(ctx, ap.subject_template, lv, sign=False) if ap.subject_template \
            else f"{lv['name']}: {money(lv['amount'])}"
        return self._eff(ap.effect, e.line_id, {"amount": e.params["amount"], "subject": subject})


class _Guard(Exception):
    """A kernel guard tripped: hand off with this reason, no money."""


class _Safe(dict):
    """Template lookups for summaries/hand-off reasons: locals, vars, params; never raises."""

    def __init__(self, local: dict, ctx: Ctx, eng: Engine):
        super().__init__(local)
        self.ctx, self.eng = ctx, eng

    def __missing__(self, key: str) -> Any:
        try:
            if key in self.eng.mold.derive:
                return self.ctx.var(key)
        except Exception:
            return "?"
        if key in self.ctx.params:
            return self.ctx.params[key]
        return self.ctx.snapshot.get(key, "?")
