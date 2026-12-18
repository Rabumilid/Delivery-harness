"""Run a ticket end to end: memo -> read world -> decide -> execute effects -> answer.

Effect idempotency key: {product}:{ticket}:{line}:{action}:{policy_version}[:{section}]
(no request_id in it). A ticket that already has a decision returns the same summary and
performs no new effects, whatever request_id it arrives under.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from typing import Any

from app import policy as policy_mod
from app import worldapi as api
from app.decide import Effect, Order, Plan, Ticket, decide, handoff, money
from app.extract import extract
from app.model_extract import merge, model_labels
from harness import events, store
from harness.world import WorldClient, WorldError

APPROVAL_CHANNEL = "refund-approvals"  # guide: without '#'
STALE_S = 150.0


# ------------------------------------------------------------------ memo

def _key(product: str, ticket_id: str) -> str:
    return f"{product}:{ticket_id}"


READ_S = 45.0             # reads retry transient errors (503, timeout, connection) up to ~45 s
RETRY_EVERY_S = 20.0
RETRY_BUDGET_S = 8 * 60.0  # then the ticket is genuinely unreadable: hand to a person


class ReadFailed(Exception):
    """A read failed after its retries: answer deferred and finish the ticket later."""


def _is_unknown(e: WorldError) -> bool:
    return bool(re.search(r"_unknown|not found|no such", e.message, re.I))


def _words(s: str) -> set[str]:
    return {w for w in "".join(c.lower() if c.isalnum() else " " for c in s).split() if len(w) >= 4}


async def _get_order(w: WorldClient, order_id: str) -> Order:
    return api.parse_order(await api.call(w, "payments_get_order", deadline_s=READ_S,
                                          order_id=order_id))


def _claim(tkey: str, product: str, ticket_id: str) -> tuple[str, dict[str, Any] | None]:
    now = time.time()
    with store.tx() as c:
        r = c.execute("SELECT * FROM decisions WHERE ticket_key=?", (tkey,)).fetchone()
        if r is None:
            c.execute("INSERT INTO decisions (ticket_key, product_id, ticket_id, state, created, "
                      "updated) VALUES (?,?,?,?,?,?)", (tkey, product, ticket_id, "deciding", now, now))
            return "new", None
        r = dict(r)
        if r["state"] == "retry":
            c.execute("UPDATE decisions SET state='deciding', updated=? WHERE ticket_key=?", (now, tkey))
            return "new", r
        if r["state"] in ("deciding", "executing") and now - r["updated"] > STALE_S:
            c.execute("UPDATE decisions SET updated=? WHERE ticket_key=?", (now, tkey))
            return "resume", r
        return r["state"], r


def _save(tkey: str, **f: Any) -> None:
    f["updated"] = time.time()
    with store.tx() as c:
        c.execute(f"UPDATE decisions SET {', '.join(k + '=?' for k in f)} WHERE ticket_key=?",
                  (*f.values(), tkey))


def _answer(row: dict[str, Any]) -> dict[str, Any]:
    st = "deferred" if row["state"] == "awaiting_approval" else "handled"
    return {"status": st, "summary": (row.get("summary") or "")[:2000]}


# ------------------------------------------------------------------ effects

async def run_effect(w: WorldClient, ctx: dict[str, Any], e: Effect, section: str) -> Any:
    key = f"{ctx['product']}:{ctx['ticket_id']}:{e.line_id}:{e.action}:{ctx['version']}" + \
          ("" if section == "main" else f":{section}")
    row = store.query_one("SELECT state, result_json FROM effects WHERE idem_key=?", (key,))
    if row and row["state"] == "done":
        return json.loads(row["result_json"] or "null")
    with store.tx() as c:
        c.execute("INSERT OR IGNORE INTO effects VALUES (?,?,?,?,?,?,?,?)",
                  (key, ctx["tkey"], e.action, json.dumps(e.params), "pending", None, time.time(),
                   time.time()))
    order_id, ticket_id, p = ctx["order_id"], ctx["ticket_id"], e.params
    reason = f"ticket {ticket_id}: {', '.join(ctx.get('clauses') or [])}"
    common = {"idempotency_key": key, "ticket_id": ticket_id, "order_id": order_id}
    if e.action == "refund":
        res = await api.call(w, "payments_refund", line_id=e.line_id, amount=p["amount"],
                             reason=reason, **common)
    elif e.action == "credit":
        res = await api.call(w, "payments_credit", line_id=e.line_id, amount=p["amount"],
                             customer=ctx.get("customer"), reason=reason, **common)
    elif e.action == "exchange":
        res = await api.call(w, "payments_exchange", line_id=e.line_id, reason=reason, **common)
    elif e.action == "replacement":
        res = await api.call(w, "payments_replacement", line_id=e.line_id, reason=reason, **common)
    elif e.action == "label":
        res = await api.call(w, "payments_label", line_id=e.line_id, free=p.get("free", False),
                             reason=reason, **common)
    elif e.action == "reply":
        res = await api.call(w, "helpdesk_reply", body=p["body"], **common)
    elif e.action == "note":
        if api.resolve(w, "helpdesk_note") is None:  # some worlds offer no internal note
            res = {"skipped": "no note tool offered"}
            events.log("note_skipped", ticket=ctx["tkey"], body=p["body"][:200])
        else:
            res = await api.call(w, "helpdesk_note", body=p["body"], **common)
    elif e.action == "set_status":
        res = await api.call(w, "helpdesk_set_status", status=p["status"], **common)
    elif e.action == "request_approval":
        res = await api.call(w, "teamchat_request_approval", channel=APPROVAL_CHANNEL,
                             amount=p["amount"],
                             subject=f"Ticket {ticket_id}, order {order_id}: {p['subject']} "
                                     f"({', '.join(ctx.get('clauses') or [])})",
                             body=f"Approve {money(p['amount'])} for ticket {ticket_id}?",
                             reason=reason, **common)
    else:
        raise WorldError(e.action, "unknown effect", retryable=False)
    with store.tx() as c:
        c.execute("UPDATE effects SET state='done', result_json=?, updated=? WHERE idem_key=?",
                  (json.dumps(res, default=str), time.time(), key))
    events.log("effect", key=key, action=e.action, params=p)
    return res


async def run_effects(w: WorldClient, ctx: dict[str, Any], effects: list[Effect],
                      section: str) -> tuple[str, Any]:
    """('ok'|'out_of_stock'|'approval:<id>'|'failed:<msg>', last result)."""
    moved = False
    for e in effects:
        try:
            res = await run_effect(w, ctx, e, section)
        except WorldError as err:
            if e.action == "replacement" and "out_of_stock" in err.message:
                return "out_of_stock", None
            events.log("effect_failed", ticket=ctx["tkey"], action=e.action, error=err.message[:300])
            await _failure_handoff(w, ctx, f"{e.action} failed: {err.message[:200]}", moved)
            return f"failed:{err.message[:200]}", None
        if e.action in ("refund", "credit", "exchange", "replacement"):
            moved = True
        if e.action == "request_approval":
            return f"approval:{api.approval_id_of(res)}", res
    return "ok", None


async def _failure_handoff(w: WorldClient, ctx: dict[str, Any], why: str, moved: bool) -> None:
    body = f"Automatic handling stopped: {why}. " + \
        ("Some money effects already ran; check payments before acting." if moved else
         "No money moved.")
    for e in (Effect("note", params={"body": body}),
              Effect("set_status", params={"status": "with_person"})):
        try:
            await run_effect(w, ctx, e, "failure")
        except WorldError as err:
            events.log("handoff_failed", ticket=ctx["tkey"], error=err.message[:300])


# ------------------------------------------------------------------ ticket.created

_retry_started: dict[str, float] = {}
_bg: set = set()


async def _retry_later(product: str, payload: dict[str, Any], virtual_now: str) -> None:
    await asyncio.sleep(RETRY_EVERY_S)
    res = await handle_ticket(product, payload, virtual_now)
    events.log("ticket_retry_done", ticket=_key(product, str(payload.get("ticket_id"))),
               status=res.get("status"), summary=str(res.get("summary"))[:200])

async def handle_ticket(product: str, payload: dict[str, Any], virtual_now: str) -> dict[str, Any]:
    ticket_id = str(payload.get("ticket_id") or "")
    if not ticket_id:
        return {"status": "rejected", "summary": "ticket.created without ticket_id"}
    tkey = _key(product, ticket_id)
    state, row = _claim(tkey, product, ticket_id)
    if state not in ("new", "resume"):
        t0 = time.monotonic()  # someone else is deciding this ticket: wait for its answer
        while row and row["state"] in ("deciding", "executing") and time.monotonic() - t0 < 40:
            await asyncio.sleep(0.25)
            row = dict(store.query_one("SELECT * FROM decisions WHERE ticket_key=?", (tkey,)))
        events.log("ticket_memo", ticket=tkey, state=row["state"] if row else None)
        if row and row["state"] in ("deciding", "executing"):
            return {"status": "deferred", "summary": "already being handled"}
        return _answer(row)  # type: ignore[arg-type]
    wk = api.world_for(product)
    if not wk:
        _save(tkey, state="done", status="rejected", summary="no live world for this product")
        return {"status": "rejected", "summary": "no live world for this product"}
    w = await api.client(*wk)
    ctx: dict[str, Any] = {"product": product, "ticket_id": ticket_id, "tkey": tkey,
                           "order_id": payload.get("order_id"), "version": "v1"}
    try:
        if state == "resume" and row and row.get("plan_json"):
            plan = Plan.from_json(json.loads(row["plan_json"]))
            ctx = json.loads(row["facts_json"])["ctx"]
        else:
            plan, ctx = await _decide(w, product, ticket_id, tkey, payload, virtual_now)
            _save(tkey, state="executing", plan_json=json.dumps(plan.to_json()),
                  policy_version=plan.policy_version, summary=plan.summary,
                  facts_json=json.dumps({"ctx": ctx}, default=str))
        return await _execute(w, tkey, ctx, plan)
    except ReadFailed as e:
        first = _retry_started.setdefault(tkey, time.monotonic())
        if time.monotonic() - first < RETRY_BUDGET_S:
            _save(tkey, state="retry", status="deferred", summary=f"read failed, retrying: {e}"[:500])
            events.log("ticket_retry_queued", ticket=tkey, error=str(e)[:300])
            _bg.add(t := asyncio.create_task(_retry_later(product, payload, virtual_now)))
            t.add_done_callback(_bg.discard)
            return {"status": "deferred", "summary": f"reading the order failed for now; will finish shortly ({str(e)[:120]})"}
        events.log("ticket_retry_exhausted", ticket=tkey, error=str(e)[:300], level="ERROR")
        await _failure_handoff(w, ctx, f"could not read data after retries: {str(e)[:150]}", moved=False)
        summary = "handed to a person: data could not be read after repeated retries"
        _save(tkey, state="done", status="with_person", summary=summary)
        return {"status": "handled", "summary": summary}
    except Exception as e:  # never leave a ticket half-handled: hand it to a person
        events.log("ticket_error", ticket=tkey, error=repr(e)[:500], level="ERROR")
        await _failure_handoff(w, ctx, f"unexpected error {type(e).__name__}", moved=False)
        summary = f"handed to a person after an unexpected error ({type(e).__name__})"
        _save(tkey, state="done", status="with_person", summary=summary)
        return {"status": "handled", "summary": summary}


async def _decide(w: WorldClient, product: str, ticket_id: str, tkey: str,
                  payload: dict[str, Any], virtual_now: str) -> tuple[Plan, dict[str, Any]]:
    now = api.to_dt(virtual_now) or datetime.now(api.ET)
    ctx: dict[str, Any] = {"product": product, "ticket_id": ticket_id, "tkey": tkey,
                           "order_id": payload.get("order_id") or None, "version": "v1"}
    policies = policy_mod.versions_for(product)
    try:
        t = api.parse_ticket(await api.call(w, "helpdesk_get_ticket", deadline_s=READ_S,
                                            ticket_id=ticket_id))
    except (WorldError, ValueError) as e:
        if isinstance(e, WorldError) and _is_unknown(e):
            return handoff(f"ticket does not exist ({str(e)[:120]})"), ctx
        raise ReadFailed(f"ticket read: {str(e)[:200]}") from e
    when = t["created_at"] or now
    pol = policy_mod.select(policies, when)
    ctx["version"] = pol.version
    if t.get("merged_into"):
        return Plan("handled", "solved", [], [], f"ticket merged into {t['merged_into']}; nothing to do",
                    policy_version=pol.version), ctx
    facts = merge(extract(t["text"]), await model_labels(t["text"]))
    email = (t["email"] or facts.customer_email or "").lower() or None
    order: Order | None = None
    order_id = payload.get("order_id") or t["order_id"] or facts.order_number_text
    try:
        if order_id:
            try:
                order = await _get_order(w, order_id)
            except WorldError as e:
                if not _is_unknown(e):
                    raise
                events.log("order_unknown", ticket=tkey, order_id=order_id)
                order_id = None  # a number that is no order: fall back to the email (R9)
        if order is None and email:  # R9: search by the customer's email, never the customer id
            found = api.parse_order_list(await api.call(w, "payments_find_orders", deadline_s=READ_S,
                                                        query=email, email=email))
            cands = []
            for f in found:
                oid = f.get("order_id") or f.get("id")
                if oid:
                    o = await _get_order(w, str(oid))
                    if not o.email or o.email == email:
                        cands.append(o)
            if len(cands) > 1:  # pick the order whose item the message names
                named = [o for o in cands if any(_words(ln.name) & _words(t["text"]) for ln in o.lines)]
                cands = named if len(named) == 1 else cands
            if len(cands) == 1:
                order, order_id = cands[0], cands[0].order_id
            elif len(cands) > 1:
                body = ("Thanks for getting in touch. We found more than one order for your email. "
                        "Please reply with the order number for this return (policy R9).\n\n"
                        "Halden Trail Support")
                plan = Plan("handled", "waiting_on_customer",
                            [Effect("reply", params={"body": body}),
                             Effect("set_status", params={"status": "waiting_on_customer"})],
                            ["R9"], f"{len(cands)} orders match the email; asked which (R9)",
                            policy_version=pol.version)
                events.log("decision", ticket=tkey, policy=pol.version, outcome=plan.outcome,
                           status=plan.status, clauses=plan.clauses, summary=plan.summary)
                return plan, ctx
        if order and email and order.email and email != order.email and not payload.get("order_id") \
                and not t["order_id"] and not facts.order_number_text:
            order = None  # email does not match the order: treat as not identified (R9 ask)
    except (WorldError, ValueError) as e:
        events.log("order_lookup_failed", ticket=tkey, error=str(e)[:300])
        raise ReadFailed(f"order lookup: {str(e)[:200]}") from e
    returns = None
    if order:
        ctx["order_id"] = order.order_id
        ctx["customer"] = order.customer_id or order.email or email
        try:
            returns = api.parse_count(await api.call(w, "helpdesk_customer_returns", deadline_s=READ_S,
                                                     customer=ctx["customer"], days=90))
        except (WorldError, ValueError) as e:
            events.log("returns_lookup_failed", ticket=tkey, error=str(e)[:300])
            raise ReadFailed(f"returns lookup: {str(e)[:200]}") from e
    lookup_failed = False
    plan = decide(facts, Ticket(ticket_id, t["text"], email, order_id), order, pol, when, returns,
                  lookup_failed)
    plan.summary = f"{plan.summary} · v{os.environ.get('APP_VERSION', 'dev')}"  # version attribution
    ctx["clauses"] = plan.clauses
    events.log("decision", ticket=tkey, policy=pol.version, outcome=plan.outcome, status=plan.status,
               clauses=plan.clauses, summary=plan.summary, signals=facts.signals,
               condition=facts.condition)
    return plan, ctx


async def _execute(w: WorldClient, tkey: str, ctx: dict[str, Any], plan: Plan) -> dict[str, Any]:
    result, _ = await run_effects(w, ctx, plan.effects, "main")
    if result == "out_of_stock":
        events.log("replacement_out_of_stock", ticket=tkey)
        result, _ = await run_effects(w, ctx, plan.fallback, "fallback")
        if result.startswith("approval:"):
            plan.after_approval = plan.fallback[1:]
            plan.summary = f"replacement out of stock; {plan.summary}; refund awaits approval (R10)"
        else:
            plan.summary = f"replacement out of stock; refunded instead (R3). {plan.summary}"
    if result.startswith("approval:"):
        aid = result.split(":", 1)[1]
        req = next(e for e in plan.effects + plan.fallback if e.action == "request_approval")
        on_reject = plan.on_reject or handoff("approval rejected").effects
        with store.tx() as c:
            c.execute("INSERT OR IGNORE INTO approvals VALUES (?,?,?,?,?,?,?,?,?)",
                      (aid, tkey, req.line_id, req.params["amount"],
                       json.dumps({"after": [e.__dict__ for e in plan.after_approval],
                                   "on_reject": [e.__dict__ for e in on_reject], "ctx": ctx}),
                       "pending", None, time.time(), time.time()))
        _save(tkey, state="awaiting_approval", status="deferred", plan_json=json.dumps(plan.to_json()),
              summary=f"{plan.summary}; approval {aid}")
        return {"status": "deferred", "summary": f"{plan.summary}; approval {aid}"[:2000]}
    if result.startswith("failed:"):
        summary = f"handed to a person after an error: {result[7:]}"
        _save(tkey, state="done", status="with_person", summary=summary)
        return {"status": "handled", "summary": summary}
    _save(tkey, state="done", status=plan.status, summary=plan.summary)
    return {"status": "handled", "summary": plan.summary[:2000]}


# ------------------------------------------------------------------ webhooks

class UnknownApproval(Exception):
    pass


async def handle_approval(product: str, envelope: dict[str, Any]) -> dict[str, Any]:
    d = envelope.get("data") or {}
    aid, decision = str(d.get("approval_id") or ""), str(d.get("decision") or "")
    row = store.query_one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
    if row is None:
        raise UnknownApproval(aid)  # may arrive before we stored it: caller retries
    with store.tx() as c:  # compare-and-set: only the first decision acts
        cur = c.execute("UPDATE approvals SET state='decided', decision=?, updated=? "
                        "WHERE approval_id=? AND state='pending'", (decision, time.time(), aid))
        first = cur.rowcount == 1
    if not first:
        events.log("approval_duplicate", approval_id=aid)
        return {"status": "handled", "summary": f"approval {aid} already processed"}
    stored = json.loads(row["after_json"])
    ctx = stored["ctx"]
    if d.get("amount") is not None and d.get("amount") != row["amount"]:
        events.log("approval_amount_mismatch", approval_id=aid, event=d.get("amount"),
                   stored=row["amount"])
    wk = api.world_for(product)
    if not wk:
        return {"status": "rejected", "summary": "no live world"}
    w = await api.client(*wk)
    effects = [Effect(**e) for e in (stored["after"] if decision == "approved" else stored["on_reject"])]
    section = "after" if decision == "approved" else "reject"
    result, _ = await run_effects(w, ctx, effects, section)  # amounts fixed at request time
    summary = (f"approval {aid} {decision}: " +
               ("executed the stored plan" if decision == "approved" else "handed to a person") +
               ("" if result == "ok" else f" ({result})"))
    _save(row["ticket_key"], state="done", status="solved" if decision == "approved" else "with_person",
          summary=summary)
    events.log("approval_done", approval_id=aid, decision=decision, result=result)
    return {"status": "handled", "summary": summary}


def handle_settled(envelope: dict[str, Any]) -> dict[str, Any]:
    d = envelope.get("data") or {}
    events.log("refund_settled", refund_id=d.get("refund_id"), order_id=d.get("order_id"),
               amount=d.get("amount"))
    return {"status": "handled", "summary": f"refund {d.get('refund_id')} settled; recorded"}


# ------------------------------------------------------------------ schedule.*

def _daily_summary(product: str, kind: str, payload: dict[str, Any]) -> str:
    rows = store.query("SELECT status, state, COUNT(*) n FROM decisions WHERE product_id=? "
                       "GROUP BY status, state", (product,))
    by: dict[str, int] = {}
    for r in rows:
        k = r["status"] or r["state"] or "unknown"
        by[k] = by.get(k, 0) + int(r["n"])
    pend = store.query_one("SELECT COUNT(*) n FROM approvals WHERE state='pending' AND ticket_key LIKE ?",
                           (f"{product}:%",))
    parts = ", ".join(f"{v} {k}" for k, v in sorted(by.items())) or "none"
    return (f"daily summary: {sum(by.values())} tickets decided ({parts}); "
            f"{int(pend['n']) if pend else 0} approvals open")


def _retry_sweep(product: str, kind: str, payload: dict[str, Any]) -> str:
    n = store.query_one("SELECT COUNT(*) n FROM decisions WHERE product_id=? AND state='retry'", (product,))
    return f"retry sweep: {int(n['n']) if n else 0} tickets waiting on a read retry"


# schedule.<job> -> read-only job. No job may move money or write to the world.
SCHEDULE_JOBS = {"daily_summary": _daily_summary, "retry_sweep": _retry_sweep}


def handle_schedule(product: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    job = kind.split(".", 1)[1] if "." in kind else kind
    fn = SCHEDULE_JOBS.get(job)
    if fn is None:
        summary = f"{kind}: no job registered for this schedule; no action taken, no money moved"
    else:
        summary = fn(product, kind, payload)
    events.log("schedule_tick", kind_=kind, product=product, job=job, known=fn is not None,
               summary=summary)
    return {"status": "handled", "summary": summary[:2000]}
