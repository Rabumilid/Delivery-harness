"""Fixed texts sent to the models: the mold format (for the mold writer and the examiner) and the
pack interface (for the builder). Kept short: they are sent on every call of their stage."""

JSON_ONLY = "\nReply with ONE JSON object only: no prose, no markdown fences. Use the short keys given."

MOLD_SPEC = """MOLD FORMAT (YAML/JSON object; the kernel validates it):
version: "1.0.0"
client: {name, timezone}
timezone: <IANA zone, e.g. "America/Chicago">   # weekday / local time / dates are read in this zone
personas: [{id, role, owns: [topic]}]
delivery_kinds: [{kind, entity, entity_key: payload.<id field>, time: <snapshot path of the item's own time>,
  text: [<snapshot paths holding customer free text>],
  gather: [{role: <read role from TOOLS>, args: {<tool arg name>: <payload.x | alias.field>}, as: <alias>, optional: bool}]}]
facts: [{name, type: enum|bool|id|ids, values: [..enum..], keywords: {value: [phrases]} or [phrases] for bool,
  safety: bool, source}]            # read from customer text only (keywords for every value); never amounts;
  # several request types in one kind -> an enum fact "intent" (values per request type + "other") that
  # every acting rule checks; record values (customer type, status, plan) are {path: ...}, NOT facts
params: [{name, value, comparison?: strictly_above|at_or_above, source}]
  # dated change: {name, value, versions: [{value, effective_from: YYYY-MM-DD, source}], source}
derive: {var: <operand>}            # named values computed from operands
calcs: [{name, inputs: [..], returns: "cents"|"money lines"|"value", spec: "exact rule text", examples: [{in: {...}, out: ...}]}]
effects: {<effect name>: {role: <write role from TOOLS>, money: bool}}
approvals: ONE object (not a list), omit when nothing needs approval. "effect" is the effect that ASKS for
  approval (role approval.request), never the money effect; rules move money only with {money, calc, approval: true}
  and the kernel asks above the limit by itself (no separate "ask approval" rule):
  {effect, param, comparison, max_lines_above: 1, subject_template, hold_template, cite: [ids],
   decision_event, on_reject: [<action objects>, e.g. {"handoff": "approval rejected"}]}
handoff: {note_effect, status_effect, status: <status value>, note_template}
replies: {effect, sign_off, style}
rules: [{id, priority (lower first), kind: <the kind or webhook type it handles> or [kinds] ("*" only for a
  rule that must run for every kind, e.g. a global safety hand-off), when: <condition> (omit = always), then: [<actions>],
  cite: [ids], summary: "short text with {vars}", source}]   # first match wins; last rule per kind = catch-all
  # cite = the client's own rule or policy ids as the client writes them; never interview question ids (those go in source)
schedule_jobs: [{name, kind: schedule.<name>, handler: <fn name>, period: day|week|run, templates: [names],
  effect: <effect name>, content: "what the output must contain", source}]
webhooks: [{type, handler: approval_decided|record_only}]
errors: {read_retry_seconds: 30, max_retries: 3}
change_policy: {applies_by: entity_created_at|delivery_time}
open_questions: [text]
OPERANDS: {fact: f} {path: alias.field} {param: p} {var: v} {calc: c, key?: k} {days_between: [<op>, "now" or <op>]}
  ({calc: c} names a calc YOU declare in calcs; days_between / len / any / all / not are written directly,
   e.g. {"days_between": [{"path": "x.date"}, "now"]}, {"any": [{"fact": "a"}, {"fact": "b"}]};
   days_between [A, B] = calendar days FROM A TO B (B minus A, negative when A is later): days SINCE a
   past date = [date, "now"]; days UNTIL a future date = ["now", date])
  {len: <op>} {lit: value} {now: true}
  TIME (client's zone): {weekday: <op>} -> "mon".."sun"; {local_time: <op>} -> "HH:MM"; {local_date: <op>};
  {hours_between: [<op>, <op>]}; {cutoff: {date: <op>, days_before: <int or op>, at: "HH:MM"}} -> a time,
  e.g. {now: true, lte: {cutoff: {date: {path: box.ship_date}, days_before: 2, at: "23:59"}}}
  PER TYPE: {param: p, key: <op>} reads a param whose value is a map, e.g. {"vip": 5000, "default": 2000}
CONDITIONS: {all: [..]} {any: [..]} {not: c} or {<operand>, <op>: <operand or literal>} with op in
  eq ne lt lte gt gte in not_in missing present   e.g. {var: age_days, gt: {param: window_days}}
ACTIONS: {handoff: "reason (id)"} {reply: <template NAME, e.g. "defect_offer">, vars: {name: <operand>}} {note: <template NAME>} {status: <value>}
  {money: <effect>, calc: <calc returning money lines>, approval: true} {effect: <effect>, args: {..}}
SOURCES: every rule, param and fact has source "<persona>.<question id>" or "page:<id>" or "brief";
  a gap gets default: true and reason. Anything the DSL cannot express becomes a calc (pure code, written later).
Amounts are integer cents. Template text is written later: name templates, do not write them."""

CALC_API = """PACK INTERFACE (pure Python, standard library only, no I/O, no imports except math/datetime/decimal):
def <name>(c):   # c gives read-only access to one item
    c.fact(name)   -> enum/bool/id value extracted from customer text
    c.path("alias.field")  -> value from the gathered snapshot (dicts/lists from world read tools)
    c.param(name)  -> policy number in force for this item
    c.var(name)    -> derived value;   c.calc(other) -> another calc's result;   c.now -> aware datetime
Return int cents, or for money: {"lines": [{"line": <line id str>, "amount": <int cents > 0>, "name": <label>}],
"total": <int cents>, "cite": [rule ids that decided the amount]}. Raise ValueError when data is missing.
Tests (pytest) build views with:
    from harness.kernel.testing import calc_view
    v = calc_view(snapshot={...}, facts={...}, params={...}, vars={...}, now="2026-01-02T10:00:00+00:00")
    assert <name>(v) == ...
and import the function with: from pack.src.calc_<name> import <name>"""

JOB_API = """SCHEDULE JOB INTERFACE (pure Python, standard library only, no I/O):
def <handler>(view):
    view.history -> list of rows for this period: {"entity", "kind", "state", "status", "rule_id",
                    "policy_version", "at", "money": {<effect name>: <int cents moved>}}
    view.period (e.g. "2026-01-02"), view.now, view.params, view.path("alias.field"), view.money(cents) -> "$1.50"
    view.items("alias") -> gathered list or []; view.count_by(items, "field") -> {value: n};
    view.sum_by(items, "field", "qty") -> {value: total}   (period and now are in the client's time zone)
    view.render(<template name>, **values) -> text from the pack's templates
    return {"effects": [{"effect": <effect name>, "args": {"body": <text>}}], "summary": <short text>}
Never move money from a job. Tests (pytest):
    from harness.kernel.testing import job_view
    v = job_view(history=[...], params={...}, templates={"<name>": "text {n}"}, period="2026-01-02")
and import the handler with: from pack.src.job_<handler> import <handler>"""

SCENARIO_SPEC = """HOLDOUT SCENARIO FORMAT (JSON). Fixtures answer world READ tools; the gate runs the real kernel.
{"id": "s-<rule>-<n>", "rules": [rule ids covered], "safety": true if money or hand-off safety is at stake,
 "fixtures": {<read tool>: [{"args": {<arg>: <value>}, "result": <tool response object>}]},
 "steps": [{"deliver": <kind>, "payload": {...}, "at": "<ISO time>", "rid": "<request id>"}
           | {"webhook": <type>, "data": {...}, "id": "<event id>"} | {"job": <schedule kind>, "at": "<ISO time>"}],
 "expect": {"rule": <rule id of the final decision>, "status": <status value or null>,
            "effects": [{"effect": <effect name>, "args": {<subset of bound args>}, "amount": <int cents or null>}],
            "no_effects": [effect names that must NOT happen], "cites": [ids the reply must cite]}}
Approval requests get ids approval-1, approval-2, ... in request order; a decision webhook uses
{"webhook": <decision event>, "data": {"approval_id": "approval-1", "decision": "approved"|"rejected"}}.
Fixture results copy the READ TOOL RESULTS nesting exactly: rule paths "<alias>.<field>" read the
tool's result stored under the gather alias, so never wrap a result in an extra key.
Hand-off and ask are rule actions, not effects: expect them via "status" (and no money effects).
Expected effect args use only the bound tool's real argument names (ids, amounts); reply wording
is checked through "cites".
Write cases from the mold only: one per rule at least, boundaries (exactly at a limit, day N vs N+1),
a duplicate delivery, a re-send under a new rid, injection text in customer fields, a schedule job tick."""
