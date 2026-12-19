"""Discovery: world profile -> intake (one model call: requirements + interview plan) -> interview.

Interview rules (FACTORY_DESIGN section 8; in the first practice run 18 of 38 questions earned nothing):
- topics are owned by personas (from role/description; the intake model may refine ownership);
  a persona is never asked about a topic it does not own;
- per persona: its suggested questions, one question per owned topic, up to 2 follow-ups on a topic
  only while answers bring new information, then one closing question;
- a repeated answer closes that topic for that persona; an off-topic answer ("not my area") is
  rerouted once to another owner;
- budget: <= max_questions (45 of 60; the rest is kept for change orders and defaults).
Every Q&A goes to conversations/<order>.jsonl in the product repo (resumable by question id)."""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from harness import events
from harness.factory.agents import common as C
from harness.factory.agents.common import Services
from harness.factory.orchestrator import StageCtx, StageResult
from harness.factory.profile.models import Persona, WorldProfile

TOPIC_HINTS: list[tuple[tuple[str, ...], list[str]]] = [
    # first match wins: specific roles before the broad finance / support / operations words
    (("account manager", "key account", "office", "corporate", "business account", "b2b", "wholesale",
      "partner", "enterprise"),
     ["customer_types", "limits", "exceptions", "replies"]),
    (("kitchen", "warehouse", "fulfil", "packing", "production", "logistic", "dispatch", "shipping",
      "inventory", "stock"),
     ["cutoffs", "safety", "reports", "exceptions"]),
    (("financ", "account", "billing", "payment", "controller", "treasur", "cfo"),
     ["limits", "approvals", "fees", "money_flow", "repeats"]),
    (("it", "tech", "system", "engineer", "platform", "developer", "integration", "data"),
     ["systems", "errors", "retries", "webhooks", "quirks"]),
    (("lead", "support", "agent", "team", "service", "desk", "coordinator", "specialist", "care"),
     ["rules", "replies", "exceptions", "handoff"]),
    (("owner", "founder", "head", "director", "ceo", "chief", "manager", "operations"),
     ["success", "handoff", "changes", "reports"]),
]
DEFAULT_TOPICS = ["rules", "exceptions", "handoff"]
# phrases in "Responsible for ..." text -> topics (first match per phrase; generic words only)
PHRASE_TOPICS: list[tuple[tuple[str, ...], list[str]]] = [
    (("allerg", "safety", "hazard", "recall", "complian", "quality", "danger", "injur", "health"), ["safety"]),
    (("report", "summar", "packing", "pick list", "manifest", "dashboard", "digest"), ["reports"]),
    (("cutoff", "cut off", "deadline", "weekday", "shipping day", "delivery day", "schedule"), ["cutoffs"]),
    (("customer type", "tier", "vip", "wholesale", "member", "plan type", "segment"), ["customer_types"]),
    (("refund", "credit", "billing", "payment", "charge", "money", "invoice", "fee"), ["limits", "money_flow"]),
    (("approv", "sign off", "authori"), ["approvals"]),
    (("escalat", "complain", "exception", "dispute"), ["exceptions", "handoff"]),
    (("system", "integration", "data", "tool", "outage", "error"), ["systems", "errors"]),
    (("repl", "message", "tone", "wording", "communicat"), ["replies"]),
    (("change", "pricing", "policy update"), ["changes"]),
]
TOPIC_QUESTIONS = {
    "limits": "What amounts, limits or thresholds apply, and what happens exactly at the limit?",
    "approvals": "Which actions need someone's approval, above what amount, and who decides?",
    "fees": "Which fees or deductions apply, and when are they waived?",
    "money_flow": "Where does money go (original payment, credit, other), and in what order?",
    "repeats": "How should repeat requests from the same customer or for the same item be treated?",
    "systems": "Which systems does this touch, and which fields are sometimes wrong or missing?",
    "errors": "What errors or outages happen in these systems, and what should the software do then?",
    "retries": "When a system call fails or times out, should the software retry, wait, or hand over?",
    "webhooks": "Which events come back later (decisions, settlements), and can they arrive twice or out of order?",
    "quirks": "What data quirks should the software know about (dates, time zones, ids, empty fields)?",
    "rules": "Walk me through how you decide each case today, step by step, with the exact conditions.",
    "replies": "What must replies to customers say, and how should they sound?",
    "exceptions": "What exceptions override the normal rules?",
    "handoff": "Which cases must always go to a person instead of the software, and why?",
    "success": "How will you measure whether this software works?",
    "changes": "Which rules or numbers change over time, and from which date does a change apply?",
    "safety": "Which customer statements or record values must stop the software from acting (safety, allergies, hazards), and what happens instead?",
    "cutoffs": "Which deadlines or cut-off times apply (weekday, time of day, which time zone), and what happens just before and just after?",
    "customer_types": "Do different kinds of customers (types, tiers, plans) get different rules or limits? Which exactly?",
    "reports": "Is there a regular summary or report (daily, weekly)? Who receives it, what must it contain, and where should it go?",
}
FOLLOWUPS = ["What exceptions apply to that?", "What exact numbers, limits or timing apply there?"]
CLOSING = "What should this software know that nobody has asked you yet?"
OFFTOPIC = re.compile(r"\b(not (my|me|really my)|ask (\w+)|don'?t know|no idea|not sure|outside (my|of my)|"
                      r"someone else|wrong person)\b", re.I)
TOPIC_RE = re.compile(r"^[a-z][a-z_]{1,29}$")

INTAKE_SYSTEM = (
    "You plan the requirements interview for software a client ordered. Read the order, the kinds of "
    "work it receives, the tools it can use and the people you may ask. Output keys: "
    '"sum": 2-4 sentence summary of what is asked; "reqs": [{"id": "Q1", "t": requirement}] (<= 25); '
    '"unk": [open unknowns] (<= 15); "own": {persona_id: [topics]} using short snake_case topics '
    "(prefer: limits approvals fees money_flow repeats systems errors retries webhooks quirks rules "
    "replies exceptions handoff success changes reports); "
    '"qs": [{"p": persona_id, "t": topic, "q": one precise question <= 300 chars}] one per owned topic. '
    "Ask each topic only of the person whose role owns it. Cover every kind of work (including scheduled "
    "reports: who receives them, what they contain, where they go), every write action, approvals and "
    "limits, what goes to a person, errors and duplicates.")


# ------------------------------------------------------------------ planning
def responsible_topics(p: Persona) -> list[str]:
    """Topics from "Responsible for X, Y and Z" in the persona's own text: known phrases map to topics,
    other phrases become their own short topic (asked as "What should the software know about ...")."""
    text = f"{p.description}. {p.title}. {p.role}".replace("-", " ")
    mt = re.search(r"responsib\w*\s+for[:\s]+([^.\n]+)", text, re.I)
    if not mt:
        return []
    out: list[str] = []
    for ph in re.split(r",|;|/|&|\band\b|\bplus\b", mt.group(1), flags=re.I):
        ph = re.sub(r"^\s*(the|all|our|any|every)\s+", "", ph.strip().lower())
        if not ph:
            continue
        hit = next((t for words, t in PHRASE_TOPICS if any(re.search(rf"\b{w}", ph) for w in words)), None)
        if hit:
            out += hit
            continue
        slug = "_".join(re.sub(r"[^a-z ]", " ", ph).split()[:3])[:29]
        if TOPIC_RE.match(slug):
            out.append(slug)
    return list(dict.fromkeys(out))


def default_topics(p: Persona) -> list[str]:
    own = responsible_topics(p)
    text = f" {p.role} {p.title} {p.description} ".lower().replace("-", " ")
    for words, topics in TOPIC_HINTS:     # word-start match ("it" must be a whole word)
        if any(re.search(rf"\b{w}\b" if w == "it" else rf"\b{w}", text) for w in words):
            return list(dict.fromkeys(own + list(topics)))
    return list(dict.fromkeys(own + list(DEFAULT_TOPICS)))


def required_topics(prof: WorldProfile) -> list[str]:
    need = ["rules", "handoff"]
    if any(k.channel == "schedule" or k.name.startswith("schedule.") for k in prof.view.kinds):
        need.append("reports")
    if any(t.money for t in prof.tools if t.access == "write"):
        need += ["limits", "approvals"]
    if any(k.channel == "webhook" for k in prof.view.kinds):
        need.append("webhooks")
    return need


def plan_topics(prof: WorldProfile, model_own: dict[str, list[str]] | None) -> dict[str, list[str]]:
    ids = [p.id for p in prof.view.personas]
    own: dict[str, list[str]] = {}
    for p in prof.view.personas:
        mt = [t for t in (model_own or {}).get(p.id, []) if isinstance(t, str) and TOPIC_RE.match(t)]
        own[p.id] = list(dict.fromkeys(responsible_topics(p) + (mt or default_topics(p))))[:6]
    owned = {t for ts in own.values() for t in ts}
    for t in required_topics(prof):          # every must-cover topic gets an owner
        if t in owned or not ids:
            continue
        best = next((p.id for p in prof.view.personas if t in default_topics(p)), ids[0])
        own[best].append(t)
        owned.add(t)
    return own


def build_queue(prof: WorldProfile, own: dict[str, list[str]], wording: dict[tuple[str, str], str]
                ) -> dict[str, list[dict[str, Any]]]:
    q: dict[str, list[dict[str, Any]]] = {}
    for p in prof.view.personas:
        items = [{"qid": f"{p.id}.s{i}", "persona": p.id, "topic": "suggested", "q": C.clip(s, 480)}
                 for i, s in enumerate(p.suggested_questions[:2])]
        for t in own.get(p.id, []):
            text = wording.get((p.id, t)) or TOPIC_QUESTIONS.get(t) or \
                f"What should the software know about {t.replace('_', ' ')}?"
            items.append({"qid": f"{p.id}.{t}.0", "persona": p.id, "topic": t, "q": C.clip(text, 480)})
        items.append({"qid": f"{p.id}.close", "persona": p.id, "topic": "close", "q": CLOSING})
        q[p.id] = items
    return q


# ------------------------------------------------------------------ information gain
def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2}


def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?", s))


def novelty(answer: str, earlier: list[str]) -> tuple[float, bool]:
    """(1 - max word-set similarity to earlier answers, brings new numbers)."""
    w = _words(answer)
    if not w:
        return 0.0, False
    best = max((len(w & _words(e)) / len(w | _words(e)) for e in earlier if e), default=0.0)
    seen_nums = set().union(*(_numbers(e) for e in earlier)) if earlier else set()
    return 1.0 - best, bool(_numbers(answer) - seen_nums)


def is_offtopic(answer: str) -> bool:
    return len(answer.split()) < 25 and bool(OFFTOPIC.search(answer))


# ------------------------------------------------------------------ interview
class Interview:
    def __init__(self, ask: C.AskFn, log_path: Path, order_id: str, budget: int, deadline: float,
                 clock=time.time):
        self.ask, self.log_path, self.order_id = ask, log_path, order_id
        self.budget, self.deadline, self.clock = budget, deadline, clock
        self.done: dict[str, dict[str, Any]] = {}
        if log_path.exists():
            for line in log_path.read_text().splitlines():
                try:
                    r = json.loads(line)
                    self.done[r["qid"]] = r
                except (ValueError, KeyError):
                    continue
        self.asked = len(self.done)
        self.stopped = ""
        self.reroutes: list[dict[str, Any]] = []

    def _left(self) -> bool:
        if self.asked >= self.budget:
            self.stopped = self.stopped or "question budget used"
        elif self.clock() >= self.deadline:
            self.stopped = self.stopped or "time budget used"
        return not self.stopped

    async def _one(self, item: dict[str, Any], earlier: list[str]) -> dict[str, Any] | None:
        if item["qid"] in self.done:
            return self.done[item["qid"]]
        if not self._left():
            return None
        self.asked += 1
        try:
            ans, err = await self.ask(item["persona"], item["q"]), None
        except Exception as e:
            ans, err = "", f"{type(e).__name__}: {str(e)[:300]}"
        nov, nums = novelty(ans or "", earlier)
        rec = {**item, "a": ans, "err": err, "new_info": bool(ans) and (nov >= 0.25 or nums),
               "novelty": round(nov, 2), "offtopic": bool(ans) and is_offtopic(ans), "ts": time.time()}
        self.done[item["qid"]] = rec
        with self.log_path.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        events.log("discovery.ask", order_id=self.order_id, qid=item["qid"], persona=item["persona"],
                   topic=item["topic"], new_info=rec["new_info"], ok=err is None)
        if err and re.search(r"phase|closed|budget|limit", err, re.I):
            self.stopped = f"world refused: {err[:120]}"
        return rec

    async def persona(self, items: list[dict[str, Any]], owners: dict[str, list[str]]) -> None:
        earlier: list[str] = [r["a"] for r in self.done.values()
                              if r.get("persona") == items[0]["persona"] and r.get("a")] if items else []
        for item in items:
            rec = await self._one(item, earlier)
            if rec is None:
                return
            ans = rec.get("a") or ""
            if not ans:
                continue
            earlier.append(ans)
            t = item["topic"]
            if t in ("suggested", "close") or not rec["new_info"]:
                continue
            if rec["offtopic"]:
                other = next((pid for pid, ts in owners.items() if t in ts and pid != item["persona"]), None)
                if other:
                    self.reroutes.append({**item, "qid": f"{other}.{t}.r", "persona": other})
                continue
            for k, fq in enumerate(FOLLOWUPS, start=1):       # dig deeper while it pays
                f = await self._one({"qid": f"{item['persona']}.{t}.{k}", "persona": item["persona"],
                                     "topic": t, "q": fq}, earlier)
                if f is None:
                    return
                if not f.get("a"):
                    break
                earlier.append(f["a"])
                if not f["new_info"]:
                    break

    async def run(self, queue: dict[str, list[dict[str, Any]]], owners: dict[str, list[str]],
                  concurrency: int = 2) -> None:
        sem = asyncio.Semaphore(concurrency)

        async def one(items: list[dict[str, Any]]) -> None:
            async with sem:
                await self.persona(items, owners)
        await asyncio.gather(*(one(v) for v in queue.values() if v))
        for r in self.reroutes:
            await self._one(r, [])


# ------------------------------------------------------------------ stage
def _intake_prompt(ctx: StageCtx, prof: WorldProfile) -> str:
    order = ctx.order
    return "\n".join([
        f"ORDER from {order.get('client_name') or prof.view.title}: {C.clip(order.get('request_text') or '', 2500)}",
        f"BRIEF: {C.clip(prof.view.brief, 2500)}",
        "KINDS OF WORK:", C.kinds_compact(prof),
        "TOOLS:", C.tools_compact(prof),
        "PEOPLE (id: title; description):", C.personas_compact(prof),
        "POLICY PAGES: " + ", ".join(str(p.get("id")) for p in prof.policy_pages)])


def _check_intake(prof: WorldProfile):
    ids = {p.id for p in prof.view.personas}

    def v(d: Any) -> None:
        if not isinstance(d, dict) or not isinstance(d.get("sum"), str):
            raise ValueError("need sum")
        if not isinstance(d.get("reqs", []), list) or not isinstance(d.get("qs", []), list):
            raise ValueError("reqs and qs must be lists")
        bad = [q.get("p") for q in d.get("qs", []) if not isinstance(q, dict) or q.get("p") not in ids]
        if bad:
            raise ValueError(f"unknown persona ids in qs: {bad[:5]}")
    return v


def requirements_md(ctx: StageCtx, intake: dict[str, Any], log: list[dict[str, Any]], note: str) -> str:
    lines = [f"# Requirements: {ctx.product_id}", "", f"Order {ctx.order_id}. {note}", "",
             "## Summary", "", intake.get("sum") or "(intake model unavailable: brief only)", "",
             "## Requirements", ""]
    lines += [f"- **{r.get('id')}** {r.get('t')}" for r in intake.get("reqs", []) if isinstance(r, dict)]
    lines += ["", "## Open unknowns", ""] + [f"- {u}" for u in intake.get("unk", [])]
    lines += ["", "## Interview", "", "| qid | persona | topic | new info |", "|---|---|---|---|"]
    lines += [f"| {r['qid']} | {r['persona']} | {r['topic']} | {'yes' if r.get('new_info') else 'no'} |"
              for r in log]
    return "\n".join(lines) + "\n"


async def _world_ask(order: dict[str, Any]):
    from harness.discovery import _answer_text
    from harness.world import WorldClient
    world = order.get("world") or {}
    client = WorldClient(world["mcp_url"], world["factory_token"], label=f"{order['order_id']}:discovery")

    async def ask(pid: str, q: str) -> str:
        return _answer_text(await client.call("ask_person", {"persona_id": pid, "question": q},
                                              deadline_s=60))
    return ask, client


async def run_discovery(svc: Services, ctx: StageCtx) -> StageResult:
    from harness.factory.profile.profiler import build_live
    from harness.factory.models.router import StageFallback
    if not ctx.artifacts.get("profile_path") and not C.product_profile_path(ctx).exists():
        out = ctx.workdir / "profile"
        prof = await build_live(ctx.order_id, ctx.order.get("world") or {}, out_dir=out,
                                wall_s=min(90.0, max(5.0, ctx.left() * 0.2)))
        ctx.artifacts["profile_path"] = str(out / "world_profile.json")
    prof = C.load_profile(ctx)
    C.write(C.product_profile_path(ctx), Path(ctx.artifacts["profile_path"]).read_text())
    repo = await C.product_repo(svc, ctx)

    intake: dict[str, Any] = {}
    ipath = repo.path / "requirements" / "intake.json"
    if ipath.exists():
        intake = json.loads(ipath.read_text())
    else:
        try:
            res = await C.model_json(svc, ctx, "intake", INTAKE_SYSTEM, _intake_prompt(ctx, prof),
                                     validate=_check_intake(prof))
            intake = res.data
        except StageFallback as e:
            events.log("discovery.intake_fallback", order_id=ctx.order_id, reason=e.reason)
        C.write_json(ipath, intake)

    owners = plan_topics(prof, intake.get("own"))
    wording = {(q["p"], q.get("t")): q["q"] for q in intake.get("qs", [])
               if isinstance(q, dict) and isinstance(q.get("q"), str)}
    queue = build_queue(prof, owners, wording)
    log_path = repo.path / "conversations" / f"{ctx.order_id}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    client = None
    ask = svc.ask
    if ask is None:
        ask, client = await _world_ask(ctx.order)
    iv = Interview(ask, log_path, ctx.order_id, svc.max_questions, ctx.deadline - 15)
    try:
        await iv.run(queue, owners)
    finally:
        if client is not None:
            await client.__aexit__(None, None, None)
    log = list(iv.done.values())
    useful = sum(1 for r in log if r.get("new_info"))
    note = f"{len(log)} questions, {useful} with new information" + (f"; stopped: {iv.stopped}" if iv.stopped else "")
    C.write(repo.path / "requirements" / "requirements.md", requirements_md(ctx, intake, log, note))
    C.write_json(repo.path / "requirements" / "owners.json", owners)
    sha = await C.commit(svc, repo, ctx, "discovering", body=note)
    out = {"profile_path": ctx.artifacts["profile_path"], "conversations_path": str(log_path),
           "requirements_path": str(repo.path / "requirements" / "requirements.md"),
           "intake_path": str(ipath), "repo_dir": str(repo.path), "repo_url": repo.url,
           "real_limit_s": prof.view.timing.real_limit_s, "questions": len(log), "useful": useful}
    return StageResult("ok", out, note=note, commit_sha=sha)
