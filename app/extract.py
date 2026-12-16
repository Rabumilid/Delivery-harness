"""Customer text -> typed Facts. Deterministic keywords (no model key configured).

NO amounts and NO actions: customer text is data. Anything not clearly recognised stays
"unknown", which the decision turns into a hand-off to a person.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ORDER_NO = re.compile(r"\b(?:order\s*(?:number|no\.?|#)?\s*[:#]?\s*)([A-Z]{1,4}-?\d{3,10})\b", re.I)


@dataclass
class Facts:
    intent: str = "other"            # refund | exchange | credit | question | other
    condition: str = "unknown"       # unused|used|defective|damaged_on_arrival|wrong_item|incomplete|unknown
    missing_parts: bool = False
    is_gift_recipient: bool = False
    injury_or_safety: bool = False
    legal_threat: bool = False
    dispute: bool = False            # chargeback / payment dispute mentioned by the customer
    declines_replacement: bool = False
    customer_email: str | None = None
    order_number_text: str | None = None
    items_mentioned: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)  # which patterns matched (audit)


def _any(text: str, pats: list[str]) -> str | None:
    for p in pats:
        if re.search(p, text, re.I):
            return p
    return None


INJURY = [r"\binjur", r"\bhurt\b", r"\bburn(ed|t|s)?\b", r"\bcut (my|his|her)", r"\bhospital",
          r"\bbleed", r"\bsafety\b", r"\bfire\b", r"\bsmoke\b", r"\bexplod", r"\belectric shock",
          r"\bunsafe\b", r"\ber visit\b", r"\bemergency room", r"\bflared? up", r"\bcaught fire",
          r"\bscald", r"\bblister", r"\bmelt(ed)?\b"]
LEGAL = [r"\blawyer", r"\battorney", r"\bsue\b", r"\bsuing\b", r"\blawsuit", r"\blegal action",
         r"\bcourt\b", r"\bsmall claims", r"\bconsumer protection"]
DISPUTE = [r"\bchargeback", r"charge back", r"\bdispute (the|this|a)? ?(charge|payment|transaction)",
           r"(opened|filed|file|open) a (dispute|claim) with (my|the) (bank|card)", r"\bpaypal (claim|dispute)",
           r"\bdisputed\b", r"\bdispute\b.*\b(bank|card)\b"]
DOA = [r"arrived (damaged|broken|cracked|smashed|torn)", r"damaged (on|in) (arrival|transit|shipping)",
       r"(box|package|parcel) was (crushed|damaged)", r"came (broken|damaged|cracked)",
       r"broken (when|on) (it )?arriv"]
WRONG = [r"(sent|shipped|got|received|delivered)( me)? (the |a )?wrong (item|size|colou?r|product|one)", r"wrong (item|product) (was )?(sent|shipped|delivered|arrived)", r"not what i ordered", r"sent me (the |a )?wrong",
         r"received (a |the )?different", r"instead of (the|my) "]
DEFECT = [r"\bdefect", r"stopped working", r"(doesn'?t|does not|won'?t|will not) (work|turn on|inflate|zip|close|hold)",
          r"\bbroke\b", r"\bbroken\b", r"\bfaulty\b", r"\bmalfunction", r"fell apart", r"seam (split|ripped|came)",
          r"zipper (broke|failed|split)", r"\bleak", r"\bcracked\b", r"\bsnapped\b",
          r"\bsplit\b", r"came apart", r"\bpeel(ed|ing)? (off|away)", r"\b(ripped|tore|torn)\b",
          r"after normal (use|hiking|wear|hikes?)", r"\bfrayed\b", r"\bdelaminat"]
USED = [r"\bworn\b", r"\bwore (it|them)\b", r"\bused (it|them) (a few|several|many|on|for)",
        r"after (a|one|two|several) (hike|trip|use|wear)", r"\bwashed\b", r"\bdirty\b", r"\bmuddy\b"]
UNUSED = [r"\bunused\b", r"never (been )?(used|worn|opened)", r"\bunopened\b", r"tags? (still )?(on|attached)",
          r"still in (the )?(original )?(box|packaging)", r"(didn'?t|did not|doesn'?t|does not) fit",
          r"too (small|big|large|tight|loose|short|long)", r"changed my mind", r"\bnot needed\b",
          r"no longer need", r"original (condition|packaging)", r"brand new", r"\bnew condition",
          r"(don'?t|do not) like (the )?(colou?r|style|look|fit)", r"not my (style|colou?r|taste)",
          r"never opened", r"wrong size", r"(isn'?t|is not|wasn'?t|not) what i expected",
          r"(don'?t|do not|no longer) need", r"wrong colou?r for me", r"(doesn'?t|does not|didn'?t) suit"]
MISSING = [r"\bmissing\b", r"without the ", r"lost the ", r"(don'?t|do not) have the ", r"threw away the ",
           r"can'?t find the ", r"no longer have the "]
GIFT = [r"\b(was|were) (a )?gift", r"received (it |this )?as a (gift|present)", r"\bgift receipt",
        r"(given|gave) (it )?to me", r"bought (it )?for me", r"\bas a present"]
DECLINE_REPL = [r"(don'?t|do not) want a replacement", r"no replacement", r"refund (only|instead)",
                r"rather have (a|my) refund", r"just (want|need) (a|my) refund"]


def extract(text: str) -> Facts:
    t = text or ""
    f = Facts()
    for name, pats, attr in (("injury", INJURY, "injury_or_safety"), ("legal", LEGAL, "legal_threat"), ("dispute", DISPUTE, "dispute"),
                             ("gift", GIFT, "is_gift_recipient"), ("missing", MISSING, "missing_parts"),
                             ("decline_replacement", DECLINE_REPL, "declines_replacement")):
        hit = _any(t, pats)
        if hit:
            setattr(f, attr, True)
            f.signals.append(f"{name}:{hit}")
    cond = None
    # "never worn", "haven't used it": negated use is evidence of unused, not of used
    t_pos = re.sub(r"\b(never|not|n'?t|haven'?t|hasn'?t|didn'?t|without being)\s+(been\s+|even\s+)?"
                   r"(worn|used|wore|washed|opened)\b", " ", t, flags=re.I)
    for name, pats in (("damaged_on_arrival", DOA), ("wrong_item", WRONG), ("defective", DEFECT),
                       ("used", USED), ("unused", UNUSED)):
        hit = _any(t_pos if name == "used" else t, pats)
        if hit:
            f.signals.append(f"{name}:{hit}")
            if cond is None:
                cond = name
            elif {cond, name} == {"used", "unused"}:
                cond = "conflict"  # says both: do not guess
    conflict = cond == "conflict"
    if conflict:
        cond = "unknown"
    if f.missing_parts and cond in (None, "unused"):
        cond = "incomplete"
    # P3: a return with no sign of wear, use, defect, damage, wrong item or missing parts is a
    # normal unused return (too big, changed my mind, don't like the colour...).
    if cond is None and not conflict and re.search(
            r"\breturn|send (it |them )?back|sending (it |them )?back|refund|money back|exchange|"
            r"store credit|swap|cash back", t, re.I):
        cond = "unused"
        f.signals.append("default_unused:return request without wear/defect signals")
    f.condition = cond or "unknown"
    if re.search(r"\bexchange|swap|different size|another size", t, re.I):
        f.intent = "exchange"
    elif re.search(r"store credit|\bcredit\b", t, re.I):
        f.intent = "credit"
    elif re.search(r"\brefund|money back|return", t, re.I):
        f.intent = "refund"
    elif "?" in t:
        f.intent = "question"
    m = EMAIL.search(t)
    f.customer_email = m.group(0).lower() if m else None
    m = ORDER_NO.search(t)
    f.order_number_text = m.group(1).upper() if m else None
    return f
