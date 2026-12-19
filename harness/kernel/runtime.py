"""The runtime kernel: runs ANY domain pack against a world, enforcing the safety rules itself.

    deliver(kind, payload)  -> dedupe request -> entity memo -> gather -> extract -> decide ->
                               guard -> execute -> record                 (FACTORY_DESIGN section 10)
    webhook(msg_id, event)  -> dedupe webhook-id and event id -> mold handler (approval decided ...)
    schedule.<name>         -> pack job handler, idempotent per (job, period), never money
    drain_retries()         -> deferred items (read failures, interrupted writes) run again;
                               after max retries -> the mold's hand-off

Nothing here names a client, a tool or a number: all of that comes from the pack."""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from harness import events
from harness.kernel.execute import run_calls
from harness.kernel.extract import ModelExtract, extract
from harness.kernel.gather import ReadFailed, gather
from harness.kernel.guards import Call, GuardCtx, prepare
from harness.kernel.rules import _tz
from harness.kernel.jobs import JobView, history_rows, period_bounds, period_key, to_effects
from harness.kernel.manifest import Manifest, check_manifest
from harness.kernel.mold import Mold, params_at
from harness.kernel.pack import Pack
from harness.kernel.plan import Effect, Plan
from harness.kernel.rules import get_path
from harness.kernel.state import KernelStore

APPROVED = {"approved", "approve", "accepted", "accept", "yes", "true", "granted", "ok"}
REJECTED = {"rejected", "reject", "denied", "deny", "declined", "decline", "no", "false"}


def _parse_time(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            try:
                return datetime.fromisoformat(v[:10])
            except ValueError:
                return None
    return None


def policy_version(mold: Mold, when: datetime | None) -> str:
    """Label of the parameter set in force: the latest dated version that applies, else 'start'."""
    best: tuple[datetime, str] | None = None
    for p in mold.params:
        for v in p.versions:
            if v.effective_from in ("start", "", None) or when is None:
                continue
            k = _parse_time(v.effective_from)
            if k is None:
                continue
            w = when
            if k.tzinfo is None and w.tzinfo is not None:
                k = k.replace(tzinfo=w.tzinfo)
            elif k.tzinfo is not None and w.tzinfo is None:
                w = w.replace(tzinfo=k.tzinfo)
            if k <= w and (best is None or k > best[0]):
                best = (k, v.effective_from)
    return f"p:{best[1] if best else 'start'}"


def _strip(snap: dict[str, Any], paths: list[str]) -> dict[str, Any]:
    """Copy of the snapshot without customer text (it only feeds extraction)."""
    import copy
    out = copy.deepcopy(snap)
    for p in paths:
        parts = p.split(".")
        cur: Any = out
        for part in parts[:-1]:
            cur = cur.get(part) if isinstance(cur, dict) else None
        if isinstance(cur, dict):
            cur.pop(parts[-1], None)
    return out


def _call_json(c: Call) -> dict[str, Any]:
    return {"effect": asdict(c.effect), "tool": c.tool, "args": c.args, "key": c.key,
            "money": c.money, "role": c.role}


def _call_from(d: dict[str, Any]) -> Call:
    return Call(Effect(**d["effect"]), d["tool"], d["args"], d["key"], d["money"], d["role"])


def _last_status(calls: list[dict[str, Any]], default: str) -> str:
    st = default
    for c in calls:
        s = (c["effect"].get("params") or {}).get("status")
        if isinstance(s, str) and c["effect"].get("role", "").startswith("status."):
            st = s
    return st


class Kernel:
    def __init__(self, pack: Pack, product: str, world: Any, store: KernelStore, *,
                 world_tools: dict[str, dict[str, Any]] | None = None,
                 log: Callable[..., None] | None = None, model_extract: ModelExtract | None = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 sleep: Callable[[float], Any] = asyncio.sleep):
        if pack.manifest is None or pack.engine is None:
            raise ValueError("pack has no manifest or engine")
        self.pack, self.mold, self.engine = pack, pack.mold, pack.engine
        self.man: Manifest = pack.manifest
        self.product, self.world, self.store = product, world, store
        self.world_tools = world_tools if world_tools is not None else dict(getattr(world, "tools", {}))
        self.log = log or events.log
        self.model_extract = model_extract
        self.clock, self.wall, self.sleep = clock, wall, sleep
        self._kinds = {k.kind: k for k in self.mold.delivery_kinds}
        self._jobs = {j.get("kind") or f"schedule.{j['name']}": j for j in self.mold.schedule_jobs}
        self._locks: dict[str, asyncio.Lock] = {}
        self.retry_base_s = float(self.mold.errors.get("read_retry_seconds", 45))
        self.max_retries = int(self.mold.errors.get("max_retries", 5))
        self.load_issues = check_manifest(self.man, self.mold, self.world_tools)
        if self.load_issues:
            self.log("kernel.manifest_issues", product=product, issues=self.load_issues[:20])

    def _lock(self, entity: str) -> asyncio.Lock:
        return self._locks.setdefault(entity, asyncio.Lock())

    def _rt(self) -> dict[str, Any]:
        return {"clock": self.clock, "sleep": self.sleep}

    # deliver -------------------------------------------------------------------------------
    async def deliver(self, kind: str, payload: dict[str, Any], request_id: str = "", *,
                      now: datetime | None = None, budget_s: float = 30.0) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        if request_id:
            prev = self.store.request_get(self.product, request_id)
            if prev is not None:
                return prev
        t0 = self.clock()
        deadline = t0 + budget_s
        try:
            if kind in self._jobs:
                res = await self._job(self._jobs[kind], payload or {}, now, deadline)
            elif kind in self._kinds:
                res = await self._delivery(self._kinds[kind], payload or {}, now, deadline)
            else:
                self.log("kernel.unknown_kind", product=self.product, item_kind=kind)
                res = {"status": "rejected",
                       "summary": f"unknown delivery kind {kind}: nothing done, logged for a person"}
        except Exception as e:   # a kernel or pack bug must never crash the door or move money
            self.log("kernel.error", product=self.product, item_kind=kind, error=f"{type(e).__name__}: {e}"[:300])
            res = {"status": "rejected",
                   "summary": f"internal error ({type(e).__name__}); nothing done, logged for a person"}
        res["summary"] = str(res.get("summary", ""))[:2000]
        self.log("kernel.deliver", product=self.product, item_kind=kind, status=res["status"],
                 ms=int((self.clock() - t0) * 1000))
        if request_id and res["status"] != "deferred":
            self.store.request_put(self.product, request_id, res)
        return res

    def _entity(self, kdef: Any, payload: dict[str, Any]) -> str:
        conv = ([f"payload.{kdef.entity}_id"] if kdef.entity else []) + ["payload.id"]
        paths = ([kdef.entity_key] if kdef.entity_key else []) + [c for c in conv if c != kdef.entity_key]
        for path in paths:      # no key in the mold: the delivery convention <entity>_id, then id
            v = get_path({"payload": payload}, path)
            if isinstance(v, (str, int)) and str(v):
                return str(v)
        return ""

    def _memo_answer(self, memo: dict[str, Any]) -> dict[str, Any]:
        return {"status": "deferred" if memo["state"] == "waiting_approval" else "handled",
                "summary": memo["summary"]}

    async def _delivery(self, kdef: Any, payload: dict[str, Any], now: datetime,
                        deadline: float) -> dict[str, Any]:
        entity = self._entity(kdef, payload)
        if not entity:
            return {"status": "rejected", "summary": f"{kdef.kind} without {kdef.entity_key or 'an id'}"}
        payload = _with_entity(payload, kdef.entity_key, entity)
        async with self._lock(entity):
            memo = self.store.memo_get(self.product, entity)
            if memo and memo["state"] in ("done", "waiting_approval"):
                return self._memo_answer(memo)
            if memo and memo["state"] == "exec_retry":
                return await self._run_bundle(kdef.kind, entity, memo["plan"], now, deadline)
            try:
                snap = await gather(self.world, self.man, kdef.gather, payload, deadline=deadline,
                                    log=self.log, **self._rt())
            except ReadFailed as e:
                return self._defer(kdef.kind, entity, payload, now, f"read failed: {e}", "read_retry")
            texts = [str(v) for p in kdef.text if (v := get_path(snap, p))]
            dsnap = _strip(snap, kdef.text)
            hook = getattr(self.pack.facts, "extract", None) if self.pack.facts else None
            facts = await extract(self.mold, "\n".join(texts), dsnap, id_pattern=self.man.id_pattern,
                                  pack_hook=hook, model=self.model_extract, store=self.store,
                                  entity_scope=f"{self.product}:{entity}")
            applies = self.mold.change_policy.get("applies_by", "entity_created_at")
            when = now if applies in ("delivery_time", "virtual_now") else \
                (_parse_time(get_path(snap, kdef.time)) if kdef.time else None) or now
            params = params_at(self.mold, when)
            pv = policy_version(self.mold, when)
            plan = self.engine.decide(kdef.kind, facts, dsnap, params, now, pv)
            self.log("kernel.decision", product=self.product, entity=entity, item_kind=kdef.kind,
                     rule=plan.rule_id, outcome=plan.outcome, status=plan.status,
                     clauses=plan.clauses, policy=pv,
                     facts={k: v for k, v in facts.items() if isinstance(v, (bool, str))})
            g = GuardCtx(self.mold, self.man, self.world_tools, self.product, entity, pv, dsnap,
                         dsnap.get("payload") or {}, now, facts, texts, params)
            bundle = self._prepare(plan, g)
            return await self._run_bundle(kdef.kind, entity, bundle, now, deadline)

    def _prepare(self, plan: Plan, g: GuardCtx) -> dict[str, Any]:
        main, e1 = prepare(plan.effects, "", g)
        ap, e2 = prepare(plan.after_approval, "ap", g, approved=True)
        rj, e3 = prepare(plan.on_reject, "rj", g)
        fb, e4 = prepare(plan.fallback, "fb", g)
        errs = e1 + e2 + e3
        safe = self.engine.handoff_plan(None, "safety guard stopped the plan" if errs else
                                        "could not complete the plan", plan.clauses, g.policy_version)
        ho, e5 = prepare(safe.effects, "ho", g)
        if errs:
            self.log("kernel.guard_violation", product=self.product, entity=g.entity,
                     rule=plan.rule_id, violations=errs[:10])
            plan = Plan(safe.outcome, safe.status, safe.effects, safe.clauses,
                        f"{safe.summary} ({errs[0][:160]})", policy_version=g.policy_version,
                        rule_id="guard")
            main, ap, rj, fb = ho, [], [], []
        if e4:
            fb = []     # an unsafe fallback is replaced by the hand-off at run time
        return {"plan": plan.to_json(), "main": [_call_json(c) for c in main],
                "ap": [_call_json(c) for c in ap], "rj": [_call_json(c) for c in rj],
                "fb": [_call_json(c) for c in fb], "ho": [_call_json(c) for c in ho],
                "ho_ok": not e5, "snapshot": g.snapshot, "payload": g.payload, "approved": False}

    async def _run_bundle(self, kind: str, entity: str, bundle: dict[str, Any], now: datetime,
                          deadline: float) -> dict[str, Any]:
        plan = Plan.from_json(bundle["plan"])
        vt = now.isoformat()
        calls = [_call_from(c) for c in bundle["main"]]
        res = await run_calls(self.world, self.store, self.product, calls, deadline=deadline,
                              approval_paths=self.man.approval_id_paths, log=self.log, **self._rt())
        if res.kind == "retry":
            self.store.memo_put(self.product, entity, kind=kind, state="exec_retry", status="deferred",
                                summary=f"{plan.summary}; finishing shortly", plan=bundle,
                                policy_version=plan.policy_version, rule_id=plan.rule_id, vtime=vt)
            return self._defer(kind, entity, bundle.get("payload") or {}, now,
                               f"write failed: {res.error}", "exec_retry", memo=False)
        summary, status = plan.summary, plan.status
        if res.kind == "business":
            failed = res.failed
            use_fb = bool(bundle["fb"]) and failed is not None and \
                failed.role.split(".")[0] in ("action", "irreversible")
            seq = bundle["fb"] if use_fb else bundle["ho"]
            r2 = await run_calls(self.world, self.store, self.product, [_call_from(c) for c in seq],
                                 deadline=deadline, approval_paths=self.man.approval_id_paths,
                                 log=self.log, **self._rt())
            what = failed.effect.action if failed else "an effect"
            if use_fb:
                summary = f"{what} not possible ({res.error[:80]}); fallback done. {plan.summary}"
                status = _last_status(seq, status)
            else:
                summary = f"handed to a person: {what} failed ({res.error[:80]}); no further effects"
                status = self.mold.handoff.status
            if r2.kind != "ok":
                summary += "; the fallback did not complete, logged for a person"
        elif plan.outcome == "deferred":
            aid = res.approval_id
            if not aid:
                await run_calls(self.world, self.store, self.product,
                                [_call_from(c) for c in bundle["ho"]], deadline=deadline,
                                approval_paths=self.man.approval_id_paths, log=self.log, **self._rt())
                summary = "handed to a person: the approval request returned no id"
                status = self.mold.handoff.status
            else:
                self.store.approval_put(self.product, aid, entity,
                                        {"kind": kind, "bundle": bundle}, bundle.get("snapshot") or {})
                summary = f"{plan.summary}; approval {aid}"
                self.store.memo_put(self.product, entity, kind=kind, state="waiting_approval",
                                    status=plan.status, summary=summary, plan=bundle,
                                    policy_version=plan.policy_version, rule_id=plan.rule_id, vtime=vt)
                self.store.retry_done(self.product, entity)
                early = self.store.early_pop(self.product, aid)
                if early:
                    await self.approval_decided(aid, early)
                return {"status": "deferred", "summary": summary}
        self.store.memo_put(self.product, entity, kind=kind, state="done", status=status,
                            summary=summary, plan=bundle, policy_version=plan.policy_version,
                            rule_id=plan.rule_id, vtime=vt)
        self.store.retry_done(self.product, entity)
        return {"status": "handled", "summary": summary}

    def _defer(self, kind: str, entity: str, payload: dict[str, Any], now: datetime, error: str,
               state: str, memo: bool = True) -> dict[str, Any]:
        rows = {r["entity"]: r for r in self.store.retry_rows(self.product)}
        attempts = rows.get(entity, {}).get("attempts", 0)
        keep = payload or {}
        nxt = self.wall() + self.retry_base_s * (2 ** min(attempts, 6))
        self.store.retry_put(self.product, entity, kind, keep, nxt, error, now.isoformat())
        if memo:
            self.store.memo_put(self.product, entity, kind=kind, state=state, status="deferred",
                                summary=error[:300], vtime=now.isoformat())
        self.log("kernel.deferred", product=self.product, entity=entity, item_kind=kind, error=error[:300])
        return {"status": "deferred", "summary": f"{error[:200]}; will retry automatically"}

    # approvals / webhooks ------------------------------------------------------------------
    async def approval_decided(self, aid: str, decision: str) -> str:
        appr = self.store.approval_get(self.product, aid)
        if appr is None:
            self.store.early_put(self.product, aid, decision)
            self.log("kernel.approval_early", product=self.product, approval=aid)
            return "early"
        d = str(decision).strip().lower()
        state = "approved" if d in APPROVED else "rejected"   # unknown answers are treated as rejected
        if not self.store.approval_claim(self.product, aid, state):
            return "duplicate"
        bundle = appr["plan"]["bundle"]
        kind = appr["plan"]["kind"]
        seq = bundle["ap"] if state == "approved" else (bundle["rj"] or bundle["ho"])
        res = await run_calls(self.world, self.store, self.product, [_call_from(c) for c in seq],
                              deadline=self.clock() + 8.0, approval_paths=self.man.approval_id_paths,
                              log=self.log, **self._rt())
        memo = self.store.memo_get(self.product, appr["entity"]) or {}
        plan = Plan.from_json(bundle["plan"])
        bundle["approved"] = state == "approved"
        status = _last_status(seq, plan.status if state == "approved" else self.mold.handoff.status)
        summary = f"{memo.get('summary') or plan.summary}; {state}"
        if res.kind == "retry":
            self.store.retry_put(self.product, f"approval:{aid}", "__approval__",
                                 {"aid": aid, "state": state}, self.wall() + self.retry_base_s,
                                 res.error)
            summary += " (finishing shortly)"
        self.store.memo_put(self.product, appr["entity"], kind=kind, state="done", status=status,
                            summary=summary, plan=bundle, policy_version=plan.policy_version,
                            rule_id=plan.rule_id, vtime=memo.get("vtime") or "")
        self.log("kernel.approval_done", product=self.product, approval=aid, state=state,
                 result=res.kind)
        return state

    async def webhook(self, msg_id: str, event: dict[str, Any]) -> dict[str, Any]:
        if msg_id and not self.store.inbox_add(self.product, f"wh:{msg_id}"):
            return {"status": "duplicate"}
        etype = str(event.get("type") or "")
        wh = next((w for w in self.mold.webhooks if w.get("type") == etype), None)
        if wh is None:
            self.log("kernel.webhook_ignored", product=self.product, type=etype)
            return {"status": "ignored"}
        ev_id = get_path(event, wh["event_id"]) if wh.get("event_id") else \
            (get_path(event, "data.event_id") or get_path(event, "data.id"))
        if ev_id is not None and not self.store.inbox_add(self.product, f"ev:{etype}:{ev_id}"):
            return {"status": "duplicate"}
        handler = str(wh.get("handler") or "record_only")
        if handler == "approval_decided":
            aid = get_path(event, wh.get("approval_id", "data.approval_id"))
            dec = get_path(event, wh.get("decision", "data.decision"))
            if aid is None:
                self.log("kernel.webhook_bad", product=self.product, type=etype, why="no approval id")
                return {"status": "ignored"}
            return {"status": "ok", "result": await self.approval_decided(str(aid), str(dec))}
        if handler.startswith("deliver:"):
            return await self.deliver(handler.split(":", 1)[1], event.get("data") or {},
                                      request_id=f"wh:{msg_id}" if msg_id else "")
        self.log("kernel.webhook_recorded", product=self.product, type=etype)
        return {"status": "ok"}

    # schedule jobs -------------------------------------------------------------------------
    async def _job(self, jdef: dict[str, Any], payload: dict[str, Any], now: datetime,
                   deadline: float) -> dict[str, Any]:
        name = str(jdef["name"])
        per = str(jdef.get("period", "day"))
        tz = _tz(getattr(self.mold, "timezone", "") or "")
        lnow = now.astimezone(tz) if tz is not None and now.tzinfo is not None else now   # client's day / week
        pk = period_key(per, lnow, payload)
        payload = {"today": lnow.date().isoformat(), "tomorrow": (lnow + timedelta(days=1)).date().isoformat(),
                   "now": lnow.isoformat(), **(payload or {})}
        entity = f"{name}:{pk}"
        kind = jdef.get("kind") or f"schedule.{name}"
        async with self._lock(entity):
            memo = self.store.memo_get(self.product, entity)
            if memo and memo["state"] == "done":
                return self._memo_answer(memo)
            if memo and memo["state"] == "exec_retry":
                return await self._run_bundle(kind, entity, memo["plan"], now, deadline)
            try:
                snap = await gather(self.world, self.man, jdef.get("gather") or [], payload,
                                    deadline=deadline, log=self.log, **self._rt())
            except ReadFailed as e:
                return self._defer(kind, entity, payload, now, f"read failed: {e}", "read_retry")
            params = params_at(self.mold, now)
            pv = policy_version(self.mold, now)
            since, until = period_bounds(per, lnow)
            view = JobView(name, lnow, pk, params, snap,
                           history_rows(self.store.memos(self.product, since, until)),
                           self.pack.templates, self.mold.replies.sign_off)
            handler = self.pack.jobs.get(str(jdef.get("handler") or name))
            if handler is None:
                return {"status": "rejected", "summary": f"{name}: no job handler in the pack"}
            try:
                out = handler(view)
                items, jsum = (out.get("effects", []), str(out.get("summary") or "")) \
                    if isinstance(out, dict) else (out, "")
                effects = to_effects(items, self.mold)
            except Exception as e:
                self.log("kernel.job_error", product=self.product, job=name,
                         error=f"{type(e).__name__}: {e}"[:300])
                return {"status": "rejected", "summary": f"{name} {pk}: job failed ({type(e).__name__}); nothing sent"}
            plan = Plan("handled", "done", effects, [], jsum or f"{name} {pk}: {len(effects)} output(s)",
                        policy_version=pv, rule_id=name)
            g = GuardCtx(self.mold, self.man, self.world_tools, self.product, entity, pv, snap,
                         payload, now, {}, [], params, schedule=True)
            calls, errs = prepare(effects, "", g)
            if errs:
                self.log("kernel.guard_violation", product=self.product, entity=entity, rule=name,
                         violations=errs[:10])
                return {"status": "rejected", "summary": f"{name} {pk}: blocked by a safety guard ({errs[0][:160]}); nothing sent"}
            bundle = {"plan": plan.to_json(), "main": [_call_json(c) for c in calls], "ap": [],
                      "rj": [], "fb": [], "ho": [], "ho_ok": False, "snapshot": {},
                      "payload": payload, "approved": False}
            return await self._run_bundle(kind, entity, bundle, now, deadline)

    # retry queue ---------------------------------------------------------------------------
    async def drain_retries(self, now: datetime | None = None, budget_s: float = 30.0) -> int:
        n = 0
        for row in self.store.retry_due(self.product, self.wall()):
            n += 1
            attempts = self.store.retry_bump(self.product, row["entity"])
            vnow = _parse_time(row.get("now")) or now or datetime.now(timezone.utc)
            if row["kind"] == "__approval__":
                await self._resume_approval(row)
                continue
            if attempts > self.max_retries:
                await self._give_up(row, vnow)
                continue
            res = await self.deliver(row["kind"], row["payload"], now=vnow, budget_s=budget_s)
            if res["status"] != "deferred":
                self.store.retry_done(self.product, row["entity"])
        return n

    async def _resume_approval(self, row: dict[str, Any]) -> None:
        aid, state = row["payload"]["aid"], row["payload"]["state"]
        appr = self.store.approval_get(self.product, aid)
        if appr is None:
            self.store.retry_done(self.product, row["entity"], "dead")
            return
        b = appr["plan"]["bundle"]
        seq = b["ap"] if state == "approved" else (b["rj"] or b["ho"])
        res = await run_calls(self.world, self.store, self.product, [_call_from(c) for c in seq],
                              deadline=self.clock() + 8.0, approval_paths=self.man.approval_id_paths,
                              log=self.log, **self._rt())
        if res.kind == "ok":
            self.store.retry_done(self.product, row["entity"])

    async def _give_up(self, row: dict[str, Any], now: datetime) -> None:
        entity = row["entity"]
        memo = self.store.memo_get(self.product, entity)
        ho: list[dict[str, Any]] = []
        if memo and memo.get("plan") and memo["plan"].get("ho_ok"):
            ho = memo["plan"]["ho"]
        elif row["kind"] in self._kinds:
            pv = policy_version(self.mold, now)
            safe = self.engine.handoff_plan(None, "data could not be read after repeated retries", [], pv)
            g = GuardCtx(self.mold, self.man, self.world_tools, self.product, entity, pv,
                         {"payload": row["payload"]}, row["payload"], now)
            calls, errs = prepare(safe.effects, "ho", g)
            ho = [] if errs else [_call_json(c) for c in calls]
        res = None
        if ho:
            res = await run_calls(self.world, self.store, self.product, [_call_from(c) for c in ho],
                                  deadline=self.clock() + 8.0, approval_paths=self.man.approval_id_paths,
                                  log=self.log, **self._rt())
        ok = res is not None and res.kind == "ok"
        summary = ("handed to a person: data could not be read after repeated retries" if ok else
                   "gave up after repeated retries; could not reach a person through the tools")
        self.store.memo_put(self.product, entity, kind=row["kind"], state="done",
                            status=self.mold.handoff.status, summary=summary,
                            vtime=now.isoformat())
        self.store.retry_done(self.product, entity, "dead")
        self.log("kernel.gave_up", product=self.product, entity=entity, handed_off=ok)


def _with_entity(payload: dict[str, Any], entity_key: str, entity: str) -> dict[str, Any]:
    """The mold's own entity key always resolves: when the delivery carried the id under another name
    (found by the <entity>_id / id convention), a copy of the payload gets it under the mold's key too,
    so gather args and bindings that read that path see the id."""
    if not entity_key.startswith("payload.") or get_path({"payload": payload}, entity_key) not in (None, ""):
        return payload
    parts = entity_key[len("payload."):].split(".")
    out = dict(payload)
    cur = out
    for part in parts[:-1]:
        nxt = cur.get(part)
        cur[part] = dict(nxt) if isinstance(nxt, dict) else {}
        cur = cur[part]
    cur[parts[-1]] = entity
    return out
