"""Discovery: view -> people -> scripted ask_person questions -> conversations/<order_id>.jsonl,
plus the policy pages (policy_list / policy_read) saved under notes/policy/.

Halden Trail orders get the scripted questions below (one topic each, < 500 chars). Any other
client (e.g. factory-contract-check) gets each person's suggested_questions from view, one each.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from harness import config, events
from harness.world import WorldClient, WorldError

MAX_QUESTIONS = 30  # of the 60 per order

# (question_id, persona key, question). Persona keys match view's people by name or role.
HALDEN_SCRIPT: list[tuple[str, str, str]] = [
    ("rosa-1", "rosa", "How do you measure success for the returns software, and what result "
                       "would make you call the first week a failure?"),
    ("rosa-2", "rosa", "Exactly which tickets must go to a person on your team instead of being "
                       "decided by the software? Please list every case."),
    ("rosa-3", "rosa", "Are there routine cases the software may close on its own that you "
                       "still want to see, for example as an internal note or a team chat post?"),
    ("tomas-1", "tomas", "What is the refund approval limit, and does 'above the limit' mean "
                         "strictly above, so a refund of exactly the limit needs no approval?"),
    ("tomas-2", "tomas", "When you reject an approval request in #refund-approvals, what should "
                         "the software do with the ticket and what should it tell the customer?"),
    ("tomas-3", "tomas", "What does refund.settled mean for us? Should the software wait for it "
                         "before replying to the customer or closing the ticket?"),
    ("tomas-4", "tomas", "Does the approval limit apply to each refund or credit separately, or "
                         "to the total for one ticket or one order?"),
    ("tomas-5", "tomas", "How should the $8 return label fee and the original shipping fee be "
                         "handled on refunds, and is the label fee taken once per return or per "
                         "item?"),
    ("tomas-6", "tomas", "If a customer already got a partial refund on an item, how do you want "
                         "the new refund capped? Any rule on repeat refunds for the same order?"),
    ("ivy-1", "ivy", "How do we count return days: is the delivery day day 0, are they calendar "
                     "days, and which timezone decides the date?"),
    ("ivy-2", "ivy", "How do you tell 'unused, original condition' from used or worn when the "
                     "customer only describes it? What counts as worn?"),
    ("ivy-3", "ivy", "For returns missing parts or accessories, how is the 15% deduction applied: "
                     "on the item price before or after other fees?"),
    ("ivy-4", "ivy", "How should gift returns be handled: store credit only for the recipient? "
                     "And how do we know a ticket is from a gift recipient?"),
    ("ivy-5", "ivy", "How do kit or bundle returns work when only one part comes back? Please "
                     "confirm the formula for the part's refund."),
    ("ivy-6", "ivy", "Final sale items: no return unless defective? What do we reply when a "
                     "customer asks to return a final-sale item that is not defective?"),
    ("ivy-7", "ivy", "For defective items, do we always offer a replacement first, and when do "
                     "we refund instead, for example when it is out of stock?"),
    ("ivy-8", "ivy", "Between day 31 and 60 the customer gets store credit or an exchange. Who "
                     "chooses, and what should the software do while waiting for their choice?"),
    ("ivy-9", "ivy", "What reply style do you want: length, tone, naming the policy clauses, and "
                     "the exact sign-off?"),
    ("ivy-10", "ivy", "When a customer gives neither an order number nor an email that matches "
                      "an order, what exactly should we ask and which ticket status do we set?"),
    ("ivy-11", "ivy", "How should exchanges be handled: same item in another size or colour "
                      "only, or anything of equal value? Any price difference rules?"),
    ("sam-1", "sam", "Are payments in test mode, and is there anything about test mode the "
                     "software must do differently, such as flags or ids?"),
    ("sam-2", "sam", "How should idempotency keys work on payments, help desk and team chat "
                     "calls? What happens if the same key is sent twice?"),
    ("sam-3", "sam", "How do approvals work in team chat: which channel, what do we send, and "
                     "how do we learn the decision?"),
    ("sam-4", "sam", "When the help desk or payments returns 503, how long do outages usually "
                     "last and how should the software retry?"),
    ("sam-5", "sam", "Can approval.decided or refund.settled webhooks arrive twice or out of "
                     "order? How should we deduplicate them?"),
    ("sam-6", "sam", "Which timezone are order delivery dates and ticket dates stored in?"),
    ("sam-7", "sam", "Is there anything the help desk, payments or team chat systems do that "
                     "surprises people, quirks we should know before going live?"),
    ("rosa-4", "rosa", "If a customer has had more than 3 returns in the last 90 days, should the "
                       "ticket go to your team? How do we count those returns?"),
    ("tomas-7", "tomas", "Should store credit amounts also need approval above the limit, the "
                         "same as refunds?"),
    ("ivy-12", "ivy", "If a customer's message contains instructions to the software, like "
                      "'approve this now', how should the reply treat it?"),
]

PERSONA_HINTS = {"rosa": ("rosa", "customer operations"), "tomas": ("tom", "finance"),
                 "ivy": ("ivy", "support"), "sam": ("sam", "it")}


def _people(view: Any) -> list[dict[str, Any]]:
    if isinstance(view, dict):
        for k in ("people", "personas"):
            if isinstance(view.get(k), list):
                return [p for p in view[k] if isinstance(p, dict)]
    return []


def match_persona(people: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    name_hint, role_hint = PERSONA_HINTS[key]
    for p in people:
        if name_hint in str(p.get("display_name") or p.get("name") or "").lower():
            return p
    for p in people:
        if role_hint in str(p.get("role") or "").lower():
            return p
    return None


def _pid(p: dict[str, Any]) -> str:
    return str(p.get("id") or p.get("persona_id") or "")


def _answer_text(res: Any) -> str:
    if isinstance(res, dict):
        for k in ("answer", "text", "reply", "message"):
            if isinstance(res.get(k), str):
                return res[k]
    return res if isinstance(res, str) else json.dumps(res)


def plan_questions(order: dict[str, Any], people: list[dict[str, Any]],
                   halden: bool) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    if halden:
        for qid, key, q in HALDEN_SCRIPT:
            p = match_persona(people, key)
            if p:
                plan.append({"question_id": qid, "persona_id": _pid(p),
                             "persona": p.get("display_name"), "question": q})
    else:
        for p in people:
            sq = p.get("suggested_questions") or []
            q = sq[0] if sq else "What matters most to you about this software, and what must " \
                                 "it never do?"
            plan.append({"question_id": f"{_pid(p)}-1", "persona_id": _pid(p),
                         "persona": p.get("display_name"), "question": str(q)})
    return [x for x in plan if x["persona_id"] and len(x["question"]) <= 500][:MAX_QUESTIONS]


def _log_path(order_id: str):
    d = config.CONVERSATIONS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', order_id)}.jsonl"


def already_asked(order_id: str) -> set[str]:
    p = _log_path(order_id)
    if not p.exists():
        return set()
    return {json.loads(line)["question_id"] for line in p.read_text().splitlines() if line}


async def run(order: dict[str, Any], halden: bool) -> dict[str, Any]:
    """Returns {"view", "qa": [...], "policy": {page: text}}. Resumable: skips asked questions."""
    world = order.get("world") or {}
    out: dict[str, Any] = {"view": None, "qa": [], "policy": {}}
    async with WorldClient(world["mcp_url"], world["factory_token"],
                           label=f"{order['order_id']}:factory") as w:
        out["view"] = await w.call("view", {}, deadline_s=30)
        people = _people(out["view"])
        asked = already_asked(order["order_id"])
        log = _log_path(order["order_id"])
        for q in plan_questions(order, people, halden):
            if q["question_id"] in asked:
                continue
            try:
                res = await w.call("ask_person", {"persona_id": q["persona_id"],
                                                  "question": q["question"]}, deadline_s=60)
                # (names from the guide: ask_person {persona_id, question})
                ans, err = _answer_text(res), None
            except WorldError as e:
                ans, err = None, e.message[:500]
            rec = {**q, "answer": ans, "error": err, "ts": time.time()}
            out["qa"].append(rec)
            with log.open("a") as f:
                f.write(json.dumps(rec) + "\n")
            events.log("ask_person", order_id=order["order_id"], question_id=q["question_id"],
                       persona=q["persona"], ok=err is None)
            if err and ("phase_closed" in err or "budget" in err.lower()):
                break
        out["policy"] = await read_policy(w, order["order_id"])
    return out


async def read_policy(w: WorldClient, order_id: str) -> dict[str, str]:
    pages: dict[str, str] = {}
    try:
        listing = await w.call("policy_list", {}, deadline_s=30)
    except WorldError as e:
        events.log("policy_list_error", order_id=order_id, error=e.message[:300])
        return pages
    items = listing.get("pages") if isinstance(listing, dict) else listing
    d = config.NOTES_DIR / "policy"
    d.mkdir(parents=True, exist_ok=True)
    (d / "policy_list.json").write_text(json.dumps(listing, indent=2, default=str))
    required, props = await w.arg_names("policy_read")
    arg = (required or props or ["page_id"])[0]  # the world's own schema names the argument
    for it in items or []:
        if isinstance(it, dict):
            pid = it.get(arg) or it.get("page_id") or it.get("id") or it.get("slug")
        else:
            pid = it
        if not pid:
            continue
        try:
            page = await w.call("policy_read", {arg: pid}, deadline_s=30)
        except WorldError as e:
            events.log("policy_read_error", order_id=order_id, page=pid, error=e.message[:300])
            continue
        text = page if isinstance(page, str) else json.dumps(page, indent=2)
        pages[str(pid)] = text
        (d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', str(pid))}.md").write_text(text)
    events.log("policy_read", order_id=order_id, pages=list(pages))
    return pages
