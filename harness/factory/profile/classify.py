"""Classify world tools: read / write / harness / unknown, role tags, money and irreversibility.

Generic verb lexicons only. Safety rules:
- a tool whose schema takes an idempotency key is a write, whatever its name says;
- any write with an integer amount-like argument is money (unless it only *asks* for approval);
- a write whose verb is not known to be reversible is irreversible;
- a tool we cannot place is 'unknown': never probed, never used as a read by the kernel.
"""
from __future__ import annotations

import re
from typing import Any

from harness.factory.profile.models import ToolProfile

HARNESS_TOOLS = {"view", "ask_person", "mark_build_complete", "report_change_live",
                 "practice_reset", "run_webhook_send"}
READ_VERBS = {"get", "list", "find", "search", "read", "lookup", "fetch", "query", "count",
              "show", "describe", "check", "retrieve", "browse"}
SEARCH_VERBS = {"list", "find", "search", "query", "browse"}
MONEY_VERBS = {"refund", "credit", "charge", "payout", "pay", "capture", "debit", "reimburse",
               "compensate", "invoice", "bill", "transfer", "withdraw", "deposit"}
REPLY_VERBS = {"reply", "respond", "email", "sms", "message", "answer"}
NOTE_VERBS = {"note", "comment", "annotate"}
NOTIFY_VERBS = {"post", "notify", "announce", "publish", "broadcast", "alert", "page"}
STATUS_VERBS = {"set_status", "update_status", "close", "resolve", "reopen"}
HANDOFF_VERBS = {"assign", "escalate", "transfer_to", "route", "handoff"}
APPROVAL_VERBS = {"request_approval", "ask_approval", "approve", "request_sign_off"}
# writes that can be undone in the world's own terms (create/update/book/schedule...)
REVERSIBLE_VERBS = {"create", "update", "set", "add", "tag", "label_add", "schedule", "book",
                    "reschedule", "assign", "note", "comment", "reply", "respond", "post",
                    "notify", "message", "email", "sms", "reopen", "hold", "flag", "link",
                    # account / subscription style changes that the world can undo
                    "pause", "resume", "skip", "unskip", "swap", "switch", "change", "modify", "edit",
                    "extend", "reserve", "enroll", "rename", "upgrade", "downgrade", "reactivate",
                    "restore", "move"}
IRREVERSIBLE_VERBS = {"cancel", "delete", "remove", "ship", "dispatch", "send", "void", "revoke",
                      "terminate", "destroy", "purge", "replace", "replacement", "exchange",
                      "close", "resolve", "issue", "fulfil", "fulfill", "deliver"}
DOC_ENTITIES = {"policy", "policies", "doc", "docs", "document", "documents", "kb", "faq",
                "handbook", "wiki", "page", "pages", "article", "articles", "manual"}
IDEMPOTENCY_ARGS = ("idempotency_key", "idempotencykey", "idem_key", "request_key", "dedupe_key")
MONEY_ARG = re.compile(r"^(amount|amount_cents|amount_minor|cents|price|total|value|sum|fee|cost)$")
TEXT_ARG = re.compile(r"^(text|body|message|content|note|comment|reason|subject|title|summary|"
                      r"description|question)$")
_DESC_READ = re.compile(r"^(one|the|ids?|how many|list|get|returns?|reads?|shows?|lookup|find|"
                        r"search|which|all|count)\b", re.I)
_DESC_WRITE = re.compile(r"\b(create|send|add|set|post|refund|give|issue|cancel|delete|charge|"
                         r"exchange|ask the approver|restore|update|record|mark|book|ship)\b", re.I)
_VERB_FROM_DESC = re.compile(r"^\s*([A-Za-z]+)")


def _singular(w: str) -> str:
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("xes", "ches", "shes", "sses", "zes")):
        return w[:-2]                                   # boxes -> box, addresses -> address
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def system_prefixes(names: list[str]) -> set[str]:
    """First name tokens shared by at least two tools (e.g. a service prefix)."""
    counts: dict[str, int] = {}
    for n in names:
        if "_" in n:
            counts[n.split("_", 1)[0]] = counts.get(n.split("_", 1)[0], 0) + 1
    return {p for p, c in counts.items() if c >= 2}


def classify_tool(tool: dict[str, Any], available_to: list[str],
                  prefixes: set[str] | None = None) -> ToolProfile:
    name = tool.get("name", "")
    desc = " ".join((tool.get("description") or "").split())
    schema = tool.get("inputSchema") or tool.get("input_schema") or {}
    props: dict[str, Any] = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    why: list[str] = []

    tokens = name.split("_")
    system = tokens[0] if prefixes and tokens[0] in prefixes and len(tokens) > 1 else ""
    rest = tokens[1:] if system else tokens
    joined = "_".join(rest)

    # verb: two-token verbs first (set_status, request_approval), then single tokens
    verb = ""
    for i in range(len(rest)):
        two = "_".join(rest[i:i + 2])
        if two in STATUS_VERBS | HANDOFF_VERBS | APPROVAL_VERBS:
            verb = two
            entity_tokens = rest[:i] + rest[i + 2:]
            break
    if not verb:
        for i, t in enumerate(rest):
            if t in READ_VERBS | MONEY_VERBS | REPLY_VERBS | NOTE_VERBS | NOTIFY_VERBS \
                    | REVERSIBLE_VERBS | IRREVERSIBLE_VERBS:
                verb = t
                entity_tokens = rest[:i] + rest[i + 1:]
                break
    if not verb and "approval" in name.lower() and \
            any(t in {"request", "ask", "submit", "create", "open", "new"} for t in tokens):
        verb, entity_tokens = "request_approval", []      # e.g. approvals_request, approval_create
    if not verb:
        entity_tokens = rest
    entity = _singular("_".join(entity_tokens)) if entity_tokens else (system or "")
    if verb in APPROVAL_VERBS and not entity:
        entity = "approval"

    idem = next((a for a in props if a.lower() in IDEMPOTENCY_ARGS), None)
    money_args = [a for a, s in props.items()
                  if MONEY_ARG.match(a.lower()) and (s or {}).get("type") in ("integer", "number")]
    id_args = {a: (_singular(a[:-3]) if a.endswith("_id") else _singular(a))
               for a in props if a.endswith("_id") or a in ("customer", "subject")}
    enum_args = {a: list(s["enum"]) for a, s in props.items()
                 if isinstance(s, dict) and isinstance(s.get("enum"), list)}
    text_args = [a for a, s in props.items()
                 if TEXT_ARG.match(a.lower()) and (s or {}).get("type") == "string"]

    roles: list[str] = []
    money = irreversible = False
    if name in HARNESS_TOOLS:
        access, confidence = "harness", "high"
        roles = [f"harness.{name}"]
        why.append("harness tool (factory contract)")
    else:
        if idem:
            access, confidence = "write", "high"
            why.append(f"takes {idem}")
        elif verb in READ_VERBS:
            access, confidence = "read", "high"
            why.append(f"read verb '{verb}' and no idempotency key")
        elif verb and verb not in READ_VERBS:
            access, confidence = "write", "high"
            why.append(f"write verb '{verb}'")
        elif _DESC_READ.match(desc) and not _DESC_WRITE.search(desc) and not money_args:
            access, confidence = "read", "inferred"
            why.append("no verb in name; description reads like a lookup; no idempotency key")
        else:
            access, confidence = "unknown", "none"
            why.append("no verb in name and description is not clearly a lookup")

        if not verb and access == "write":
            m = _VERB_FROM_DESC.match(desc)
            verb = (m.group(1).lower() if m else "")
        if access == "read":
            if entity in DOC_ENTITIES or system in DOC_ENTITIES:
                roles.append("policy.read" if verb in ("read", "get", "fetch", "show") else "policy.list")
            elif verb in ("approval",) or entity == "approval":
                roles.append("approval.get")
            elif verb in SEARCH_VERBS or name.endswith("s") and verb in ("get",) and not id_args:
                roles.append(f"search.{entity or 'item'}")
            else:
                roles.append(f"lookup.{entity or 'item'}")
            if entity == "approval" and "approval.get" not in roles:
                roles = ["approval.get"]
        elif access == "write":
            if verb in APPROVAL_VERBS:
                roles.append("approval.request")
                why.append("asks for approval (amount is the request, not a payment)")
            elif verb in MONEY_VERBS or money_args:
                money = True
                roles.append(f"money.{verb or 'move'}")
                if money_args:
                    why.append(f"money argument(s) {money_args}")
            elif verb in REPLY_VERBS:
                roles.append("message.reply")
            elif verb in NOTE_VERBS:
                roles.append("message.note")
            elif verb in NOTIFY_VERBS:
                roles.append("notify.post")
            elif verb in STATUS_VERBS:
                roles.append("status.set")
            elif verb in HANDOFF_VERBS:
                roles.append("handoff.assign")
            else:
                roles.append(f"action.{verb or 'unknown'}")
            if money or verb in IRREVERSIBLE_VERBS or verb not in REVERSIBLE_VERBS \
                    and verb not in APPROVAL_VERBS and verb not in STATUS_VERBS:
                irreversible = True
                why.append("irreversible: money, an irreversible verb, or a verb not known to be reversible")
            if irreversible and not money:
                roles.append(f"irreversible.{verb or 'unknown'}")
    return ToolProfile(
        name=name, description=desc[:400], system=system, verb=verb, entity=entity,
        access=access, confidence=confidence, roles=roles, money=money, irreversible=irreversible,
        idempotency_arg=idem, required=required, id_args=id_args, money_args=money_args,
        enum_args=enum_args, text_args=text_args, available_to=available_to, why=why,
        input_schema=schema)


def classify_all(tools_doc: Any) -> list[ToolProfile]:
    """tools_doc: {factory_tools, app_tools} (as saved by the harness) or a plain list."""
    if isinstance(tools_doc, dict) and ("factory_tools" in tools_doc or "app_tools" in tools_doc):
        groups = {"factory": tools_doc.get("factory_tools") or [],
                  "app": tools_doc.get("app_tools") or []}
    else:
        groups = {"factory": list(tools_doc or []), "app": []}
    by_name: dict[str, dict] = {}
    avail: dict[str, list[str]] = {}
    for grp, tools in groups.items():
        for t in tools:
            by_name.setdefault(t["name"], t)
            avail.setdefault(t["name"], []).append(grp)
    prefixes = system_prefixes(list(by_name))
    return [classify_tool(by_name[n], avail[n], prefixes) for n in sorted(by_name)]
