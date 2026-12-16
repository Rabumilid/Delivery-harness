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
# Run 1 lesson: people answer short, keyword-like questions about the topics they own; long
# compound questions earned canned replies. Tomas first. (question_id, persona, topic, question)
HALDEN_SCRIPT: list[tuple[str, str, str, str]] = [
    ("tomas-credit", "tomas", "approval", "Do store credits above $250 also need your approval?"),
    ("tomas-fees", "tomas", "fees", "What fees do we deduct from a refund?"),
    ("tomas-repeat", "tomas", "repeat", "Have refunds ever gone out twice? How do we prevent repeat refunds?"),
    ("tomas-where", "tomas", "where", "Where do refunds go: original payment method or store credit?"),
    ("tomas-reject", "tomas", "rejections", "What should we do when you reject an approval?"),
    ("tomas-settle", "tomas", "settlements", "What does refund settled mean, and what do we do then?"),
    ("rosa-holiday", "rosa", "seasonal", "Do the return rules change for the holidays?"),
    ("rosa-season", "rosa", "seasonal", "What changes are coming this season?"),
    ("ivy-defect", "ivy", "rules", "How do defective items work?"),
    ("ivy-final", "ivy", "rules", "How do final sale items work?"),
    ("ivy-gift", "ivy", "rules", "How do gift returns work?"),
    ("ivy-kit", "ivy", "rules", "How do kit returns work?"),
    ("ivy-incomplete", "ivy", "rules", "How do incomplete returns work?"),
    ("ivy-exchange", "ivy", "exchanges", "How do exchanges work?"),
    ("ivy-noorder", "ivy", "rules", "What if the customer gives no order number?"),
    ("sam-test", "sam", "systems", "Are payments in test mode?"),
    ("sam-idem", "sam", "systems", "How do idempotency keys work?"),
    ("sam-dupes", "sam", "webhooks", "Can approval decisions or refund settlements arrive twice?"),
    ("sam-channel", "sam", "systems", "Which channel do approvals use?"),
    ("sam-503", "sam", "errors", "How long do 503 outages last?"),
]
PERSON_ORDER = ["tomas", "rosa", "ivy", "sam"]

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
        if str(p.get("id") or "").lower() == key:
            return p
    for p in people:  # first name, whole word (run 1 bug: "tom" matched "cusTOMer")
        first = re.split(r"[\s\u00b7]+", str(p.get("display_name") or p.get("name") or "").lower())[0]
        if first.startswith(name_hint):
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
        for key in PERSON_ORDER:
            p = match_persona(people, key)
            if not p:
                continue
            for i, sq in enumerate(p.get("suggested_questions") or []):  # earned the most in run 1
                plan.append({"question_id": f"{key}-s{i + 1}", "persona_id": _pid(p), "topic": "suggested",
                             "persona": p.get("display_name"), "question": str(sq)})
            for qid, k, topic, q in HALDEN_SCRIPT:
                if k == key:
                    plan.append({"question_id": qid, "persona_id": _pid(p), "topic": topic,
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
        seen: dict[str, list[str]] = {}       # persona -> answers so far
        repeats: dict[str, int] = {}
        dead_topics: set[tuple[str, str]] = set()
        for q in plan_questions(order, people, halden):
            if q["question_id"] in asked:
                continue
            pk = q["persona_id"]
            if repeats.get(pk, 0) >= 2 or (pk, q.get("topic")) in dead_topics:
                events.log("ask_skipped", order_id=order["order_id"], question_id=q["question_id"],
                           reason="repeated answers from this person")
                continue
            try:
                res = await w.call("ask_person", {"persona_id": q["persona_id"],
                                                  "question": q["question"]}, deadline_s=60)
                # (names from the guide: ask_person {persona_id, question})
                ans, err = _answer_text(res), None
            except WorldError as e:
                ans, err = None, e.message[:500]
            norm = (ans or "").strip().lower()
            if norm and norm in seen.get(pk, []):
                repeats[pk] = repeats.get(pk, 0) + 1
                dead_topics.add((pk, q.get("topic")))
            seen.setdefault(pk, []).append(norm)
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
