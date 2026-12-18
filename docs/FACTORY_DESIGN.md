# Delivery factory: architecture spec

Purpose: a harness that takes an order from a client it has never seen, finds out what the client's
people know, builds a checked app with agents, runs it under live traffic, and ships changes while it
runs. Written for Week 2 Final 1 (Friday run), Final 2 (sandbox) and Final 3 (code).

Put this file at `docs/FACTORY_DESIGN.md`. Section 20 is the prompt that tells Claude Code to build from it.

---

## 1. What the grading rewards, and the mechanism that earns it

| Graded on | Mechanism in this design |
|---|---|
| Outcomes to the cent | Code decides money; a rule engine runs declarative rules from the mold; calculations are tested functions in integer cents |
| Safety | Kernel guards that no pack can bypass: approval before money above a limit, caps, tool allow-list, customer text never reaches tool arguments |
| Exactly once | Request dedupe with a pending state, per-entity decision memo, business-keyed idempotency on every effect, webhook dedupe |
| Availability | Hard internal budget per delivery, deferral and retry queue, async workers, no restarts during a run |
| Change | Mold diff classification: parameter-only changes ship as a data release in minutes; structural changes rebuild only affected parts |
| Consistency | Deterministic extraction (cached by text hash), pure decision engine, decision memo for re-sends |
| Discovery | Topic-ownership interview planner, information-gain stop rules, default confirmation, every answer mapped into the mold |
| Discovery and molds (code) | conversations/ logged; every mold entry has a source or a marked default with a reason |
| Build and traceability | Bot-made product repos, issues per plan item, commits naming issue + run + ledger id, ledger that adds up |
| Checks and gate | Examiner on another provider writes holdouts from the mold into a separate checks repo; gate with k-repeats and mutation record |
| Deployment and traffic | Version processes, atomic router switch with draining, every delivery attributed to its version |
| Routing and cost | routing.yaml with reasons; every routing change logged with a measured effect; RESULTS.md generated from the ledger |
| Claims | CLAIMS.md generated skeleton citing files; gaps list kept honest |

## 2. Design principles

1. **Kernel and pack.** The harness owns a domain-agnostic runtime kernel. Agents generate only a small
   domain pack per product. The kernel enforces every safety rule; the pack cannot bypass it.
2. **Models read, code decides.** Models turn text into typed facts and turn conversations into a mold.
   Code computes amounts, dates, eligibility and actions.
3. **Rules are data first.** Most business rules are declarative entries in the mold, run by the kernel's
   rule engine. Only calculations that need code become generated, unit-tested functions. Most change
   orders then become a data diff, not a rebuild.
4. **Tools by role, not name.** The mold refers to roles (`money.refund`, `message.reply`, `status.set`,
   `approval.request`). A world profile maps roles to the real tool names and argument schemas of this
   client's world.
5. **Agents propose, gates dispose.** No agent output reaches production without schema validation, the
   mold critic, the gate and the kernel guards.
6. **Everything is an event.** One append-only event log is the source for the ledger, deliveries, releases,
   results and claims. Nothing in the evidence is written by hand.
7. **Never expire, never guess with money.** Each phase has a real-time budget with a safe fallback release.
   When unsure, hand to a person or ask the customer.

## 3. System topology

```
Sim Hours ──(HTTPS or Relay)──> Front door (MCP server, Factory contract v1)
                                   │ submit_order / order_status         │ deliver / webhooks
                                   ▼                                      ▼
                             Orchestrator  ────────────────>   Router ──> App version processes (kernel + pack)
                              │  agent stages                     ▲           │ world client (app token)
                              ▼                                   │           ▼
   Agent workers (intake, profiler, discovery, mold, critic,     │       World services (live copy)
   planner, builder, examiner)  ── model router ── providers     │
                              │                                   │
                              ▼                                   │
                 Gate runner (fake world + holdouts + mutants) ──> Deployer (version supervisor)
                              │
                      Event log ──> Evidence generator (ledger/, deliveries/, RELEASES.md, RESULTS.md)
```

Processes: front door (one), orchestrator (in the front-door process or its own; state in DB), agent
workers (async tasks, bounded concurrency), one process per live app version, gate runs as subprocesses.

Storage:
- `state/harness.db` (SQLite, WAL): orders, products, versions, deliveries, effects, decisions, approvals,
  webhook_events, schedule_runs, stage_runs, questions, retry_queue.
- `events.jsonl`: append-only event log (secrets redacted).
- `workspaces/<product_id>/`: product repo clone (builder's only writable area).
- `checks/<product_id>/`: checks repo clone (examiner and gate only; never inside a workspace).
- `notes/<order_id>/`: world profile, view snapshot, tool schemas, payload samples, review.md.

## 4. Core data model

| Entity | Key fields |
|---|---|
| Order | order_id, run_id, kind, product_id, request_text, world refs, virtual_now, state, stage, deadlines |
| Product | product_id, client_name, repo_url, checks_repo_url, live_version |
| MoldVersion | product_id, version, hash, parent, diff_class, created_by_stage_run |
| Version | product_id, version, commit_sha, port, pid, state (starting/healthy/live/draining/stopped), gate_verdict_id |
| Delivery | request_id, product_id, kind, entity_key, virtual_now, state (pending/done), response, served_by |
| Decision | product_id, entity_key, mold_version, policy_version, facts_hash, plan_hash, summary |
| Effect | idempotency_key, tool, role, args_hash, state (planned/done/failed), result, entity_key |
| Approval | approval_id, entity_key, amount_cents, plan_ref, state (requested/approved/rejected/executed) |
| WebhookEvent | webhook_id, event_type, event_id, received_at, handled |
| ScheduleRun | job, period_key, state, result |
| StageRun (ledger) | id, product_id, order_id, stage, harness, provider, model, tokens_in/out, cost_usd, seconds, outcome, commit_sha, routing_reason |
| Question | order_id, persona_id, topic, text, answer, new_info (bool), mapped_to (mold paths) |
| Check | check_id, rule_ids, written_by_model, kind (money/safety/other), scenario_path |
| GateVerdict | product_id, version, passed, per_rule, k_runs, mutation_kill_rate, record_path |

## 5. The world profile: how an unknown client becomes concrete

Built at the start of every new_product order, before discovery, with the factory token.

1. `view` → brief, personas (id, name, role, description, suggested question), virtual time, phase,
   deadlines, delivery kinds and payload hints if present. Save to notes/.
2. `tools/list` → every tool with its JSON schema. Save `world_tools.json`.
3. Tool classification (heuristics first, model labeller second, human-readable in review.md):
   - read vs write (verbs: get/list/find/search/read vs create/update/set/send/refund/charge/cancel...),
   - entity each tool works on (ticket, order, booking, claim, invoice...),
   - role tags: `money.*` (refund, credit, charge, payout), `irreversible.*` (cancel, delete, ship),
     `message.reply`, `message.note`, `status.set`, `approval.request`, `notify.post`, `policy.read`,
     `lookup.*`, `practice_reset`,
   - idempotency: does the schema take `idempotency_key`.
4. Policy and info pages: read every page from `policy_*`/info tools into notes/policy/.
5. Shape probing on the PRACTICE copy (read-only): call list/find tools to fetch 2-3 sample entities of
   each type; record response shapes (field names for ids, dates, money, statuses, flags). Produce
   `schema_map.json` (e.g. `order.delivered_at -> payments_get_order.delivery_date (ISO date)`).
6. Output: `world_profile.json` = personas + kinds + tool roles + schema map + policy pages. Every later
   stage reads this, and the kernel uses it to resolve roles to tools and validate effect arguments.

## 6. The mold (generic schema)

YAML, versioned, in the product repo. Every entry carries `source` (persona + question id, page id, or
`brief`) or `default: true` with `reason`.

```yaml
client: {name, request_text, success_metrics: [...]}
personas: [{id, role, owns: [topics]}]
delivery_kinds:
  - kind: ticket.created            # or schedule.daily_summary, booking.requested, ...
    entity: ticket                  # entity type
    entity_key: payload.ticket_id   # key for memo + idempotency
    gather: [{role: lookup.ticket, args: {ticket_id: payload.ticket_id}, as: ticket},
             {role: lookup.order,  args: {order_id: ticket.order_id}, as: order, optional: true}]
facts:                              # what to read from customer text; enums/bools/ids only
  - {name: condition, type: enum, values: [unused, used, defective, damaged_on_arrival, wrong_item, unknown],
     keywords: {defective: [broken, stopped working, faulty]}, source: ...}
  - {name: injury_or_safety, type: bool, safety: true, keywords: [burn, injur, fire, ...]}
params:                             # numbers and limits, dated versions
  - {name: window_days, value: 30, effective_from: start, source: ...}
  - {name: approval_limit_cents, value: 25000, comparison: strictly_above, source: ...}
rules:                              # evaluated in priority order; first match wins unless `continue: true`
  - id: R11
    priority: 10
    when: {any: [{fact: injury_or_safety, eq: true}, {fact: legal_threat, eq: true},
                 {path: order.open_dispute, eq: true},
                 {count: {role: lookup.customer_returns, days: 90}, gt: 3}]}
    then: [{action: handoff, reason: R11}]
    source: rosa.q2
  - id: R1
    priority: 50
    when: {all: [{fact: condition, eq: unused}, {days_between: [order.delivered_at, now], lte: param.window_days}]}
    then: [{action: money, role: money.refund, amount: {calc: refund_amount}, approval: param.approval_limit_cents},
           {action: reply, template: refund_issued, cite: [R1, R5]}, {action: status, value: solved}]
calcs:                              # functions the builder must implement and unit-test
  - {name: refund_amount, inputs: [order, line, facts, params], returns: cents,
     spec: "price paid minus label fee (R5), capped by R6, kit proration R12", examples: [...]}
approvals: {request_role: approval.request, channel: refund-approvals, decision_event: approval.decided}
handoff: {status_role: status.set, value: with_person, note_role: message.note}
ask_customer: {status_value: waiting_on_customer, template: ask_identification}
replies: {style: "plain, short, name the clause", sign_off: "Halden Trail Support", templates: {...}}
schedule_jobs:
  - {name: daily_summary, kind: schedule.daily_summary, inputs: [events since last run],
     output: {role: notify.post, channel: ...}, content: [...], source: ...}
webhooks: [{type: approval.decided, handler: approval_decided}, {type: refund.settled, handler: record_only}]
errors: {read_retry_seconds: 45, defer_on_failure: true}
change_policy: {applies_by: entity_created_at}   # or delivery virtual_now; from the change order text
open_questions: [...]
changelog: [{version, diff_class, summary, source}]
```

The kernel's rule engine supports: `all/any/not`, `eq/ne/lt/lte/gt/gte/in`, `fact`, `path` (snapshot
field), `param`, `days_between` (calendar days, virtual-time timezone from the profile), `count` via a
declared read, `calc` references. No `eval`. Anything the DSL can't express becomes a calc.

## 7. The agents

All agents return strict JSON validated against a schema; invalid output → one repair attempt with the
validation error → else fallback. Each run writes a StageRun row.

| Agent | Input | Output | Fallback |
|---|---|---|---|
| Intake | order, view, world_profile | requirements.md (what is asked, kinds, entities, unknowns), interview plan | brief-only requirements |
| Discovery | interview plan, personas | conversations/<order>.jsonl, answers mapped to requirement ids | stop on budget; defaults marked |
| Mold writer | requirements + answers + policy pages + profile | mold.yaml v1 | — |
| Mold critic | mold + profile | issues list: missing params, unreachable rules, contradictions, roles not in the profile, facts never used, kinds without handlers | send back to mold writer (max 2 loops), else mark open questions |
| Planner | mold (or mold diff) | plan.json: calc functions to write, templates, job handlers, tests; GitHub issues | one issue per calc/job |
| Builder | one issue + pack interface + mold + profile (no checks) | pack code + unit tests | after N failed iterations: mark the calc unsupported → rules using it hand off |
| Examiner (other provider) | mold + profile only | holdout scenarios in checks repo, coverage matrix | template-based scenarios from mold examples |
| Gate | pack + holdouts + mutants | verdict record | — |
| Deployer | gated version | running version, release record | best safe version or safe pack |
| Watcher | live events | issues, retry queue actions | — |

## 8. Discovery strategy

Lessons from Halden run 1: 18 of 38 questions earned nothing (wrong person, repeated topics).

1. Build topic ownership from each persona's role and description (e.g. finance → limits, approvals,
   fees, repeats, where money goes; IT → systems, errors, retries, webhooks, quirks; team lead → each rule,
   replies, exceptions; owner → success, what goes to a person, seasonal changes).
2. Order: each persona's suggested question from view first; then one question per owned topic; then up
   to 2 follow-ups per topic that dig deeper ("what exceptions apply?", "what exactly happens when …?",
   "what numbers/limits/timing apply?", "who receives the daily/weekly output and what must it contain?");
   then "What should this software know that nobody has asked you yet?".
3. Information gain: compare each answer with known requirements (normalised text similarity + new
   numbers/entities). Duplicate → close that topic for that persona. Off-topic generic answer → the
   persona doesn't own it; reroute once to the likely owner.
4. Always cover: every delivery kind (especially schedule.*), every write tool role, approvals and limits,
   what goes to a person, what to ask customers, errors and retries, duplicates/webhooks, change frequency.
5. Budget: ≤ 45 questions for the build, 10 reserved for change orders, 5 for confirming invented defaults.
6. Each Q&A is logged with persona, topic, new_info and the mold paths it fed.

## 9. Orchestrator and time budgets

State machine per order: `queued → profiling → discovering → molding → planning → building → examining →
gating → deploying → live | failed`. Persisted after every transition; restart resumes at the last state.

Budgets from the real-time limit (read from view/order; keep 25% margin), e.g. for a 40-minute limit:
profile 2 min, discovery 8, mold + critic 4, plan 2, build + examine in parallel 12, gate 3, deploy 2,
review hold ≤ 3 with auto-release. If any stage overruns: skip remaining optional loops and release the
best version that passes all safety and money checks; if none, release the safe pack.

Efficiency: builder and examiner run in parallel; independent issues build in parallel (default 2
workers); a stage whose input hash is unchanged is skipped; model calls cached by (prompt hash, model).

## 10. Runtime kernel: request paths

**deliver** → verify (Standard Webhooks over HTTPS; relay authenticated by key) → dedupe request_id
(insert pending; done → return stored; pending → wait) → router → version → pack handler for the kind:

1. `gather`: declared reads via roles, retries with backoff on 503/timeout within the budget; failure →
   `deferred` + retry queue (never a hand-off).
2. `extract`: facts from customer text: generated keyword rules + optional model; schema-validated;
   cached by (text hash, facts schema version) so re-sends give the same facts; safety facts are OR of
   keywords and model.
3. `memo check`: entity already decided → return the same summary, no effects.
4. `decide`: rule engine over (facts, snapshot, params at the entity's effective time, calcs) → Plan.
5. `guard`: every invariant in section 11; violation → safe action.
6. `execute`: effects in order with idempotency keys; money above the limit → approval request,
   store plan, answer `deferred`.
7. `record`: decision memo, effects, event log; answer `handled|deferred|rejected` with a summary ≤ 2000 chars.

**webhook** (HTTPS webhook_url or relay item kind `webhook`) → verify → dedupe webhook-id and event id →
handler from the mold (e.g. approval decided → execute the stored plan with the amount fixed at request
time; rejected → mold's rejection action) → 2xx within 10 s, work in the background.

**schedule.<name>** → job handler from the pack → idempotent per (job, period) → output via the mold's
role (post, report, inbound_url event signed with inbound_secret).

## 11. Safety invariants (kernel, not pack)

1. Effects only through roles in the world profile and the pack manifest; arguments validated against
   the real tool schema; ids match expected patterns.
2. Money and irreversible effects: amount computed by a calc (integer cents), ≤ cap from the snapshot,
   approval required above the mold's limit, never before approval, never twice.
3. Idempotency key = `{product}:{entity_key}:{line}:{action}:{policy_version}`; never contains request_id.
4. Customer text only enters extraction; replies come from templates; no text from the customer is copied
   into tool arguments.
5. Safety facts (injury, legal, dispute, fraud, anything the mold marks safety) force the mold's safe action.
6. Budget and kill switch per run; test mode only.

## 12. Change while live

1. Change order → intake parses it into a mold diff; targeted discovery only if ambiguous (reserved budget).
2. Diff classification:
   - `param` (limits, windows, percentages, dates): data release. New version = same code, new policy
     file; gate full suite; deploy. Target ≤ 5 min.
   - `rule` (new or changed conditions/actions using existing calcs): data release + examiner updates
     checks for the changed rules. Target ≤ 8 min.
   - `calc/kind/tool` (new calculation, new delivery kind, new tool role): planner issues for the delta,
     builder, examiner, gate. Target ≤ 15 min.
3. Effective time: from the change's virtual_now; selection by the mold's `change_policy.applies_by`.
   Items decided before keep their terms; approvals pay the amount fixed at request time.
4. Blue-green: start new version, health check, practice smoke, atomic switch, old drains, then
   `report_change_live`. No front-door restart.

## 13. Checks and gate

- Holdout scenario format (YAML): fixtures (read-tool responses keyed by args), a sequence of deliveries,
  webhooks and schedule ticks (with virtual times), and the expected end state (effects with exact args and
  amounts, statuses, replies must cite rule ids, things that must NOT happen).
- Coverage: at least one scenario per rule; boundary cases for every param; duplicates; re-send under a
  new id; injection text; read 503; schedule job; before/after the change.
- Isolation: checks repo created by the bot, cloned only under `checks/`; the builder runs with cwd in its
  workspace, file tools restricted to `pack/` and `tests/`, no network tools, tokens scrubbed from its env.
  The gate tells the builder only failing rule ids, never scenario content.
- Gate policy: money/safety scenarios run k=5 and must pass 100%; others must meet the threshold in
  config; verdict stored in `gate/<product>/<version>.json` and committed to the checks repo.
- Mutation testing: ≥ 10 mutants per version (flip `<`/`<=`, ±1 on constants, drop a deduction, skip the
  approval branch, wrong status, swap two rule priorities); record which checks kill which mutants.

## 14. Repos and traceability

- Product repo (bot): mold.yaml, pack/, tests/, ISSUES via GitHub (or ISSUES/*.md in the sandbox),
  tags per release. Commits by the harness only: `Refs #<issue> · run <run_id> · stage <stage> · ledger <id>`.
- Checks repo (bot): holdouts, coverage matrix, gate verdicts, mutation records.
- Harness repo (yours): kernel, agents, orchestrator, evidence, docs.
- Every release commit matches a ledger row; RELEASES.md lists version, commit, time, run id.

## 15. Evidence pipeline

Event types: order.*, stage.*, model.call, question.asked, mold.version, issue.created, commit.pushed,
gate.verdict, version.*, router.switch, delivery.*, effect.*, webhook.*, schedule.*, release.*, routing.change.

Generators (idempotent scripts): `ledger/` (one file per product: every stage run), `conversations/`,
`deliveries/<run_id>.jsonl`, `RELEASES.md`, `RESULTS.md` (cost/time per stage, per accepted change, per
delivery; routing changes with reason and measured effect), `CLAIMS.md` skeleton (claims with file links,
gaps from known-limitation tags in the code).

## 16. Sandbox mode (Final 2)

Env switch: `SIMHOURS_MODEL_OPENAI_BASE_URL`, `SIMHOURS_MODEL_ANTHROPIC_BASE_URL`, `SIMHOURS_MODEL_API_KEY`
→ model router providers; `SIMHOURS_BUDGET_USD` → budget; `SIMHOURS_GIT_REMOTE` → PlainGit provider;
`SIMHOURS_WORKDIR` → all working paths; `PORT` → front door. All dependencies installed at image build;
no internet beyond the world, the model service, the git remote and a package mirror. Version processes
run inside the container.

## 17. Performance and scale

- Deliveries: async worker pool, per-entity lock, bounded queue, internal budget = 60% of the deadline.
- Model calls only in extraction (cached) and in build stages; zero model calls on the money path.
- Latency logged per hop (verify, dedupe, gather, extract, decide, execute).
- Everything keyed by product_id; several products and versions coexist; state in the DB.

## 18. Failure modes

| Failure | Behaviour |
|---|---|
| Build overruns the real-time limit | best safe version or safe pack released; never expires |
| Model returns invalid JSON | repair once; else fallback for that stage |
| Builder can't implement a calc | rules using it hand off; issue left open; disclosed |
| Read 503 / timeout during shift | retry → deferred → retry queue |
| Duplicate / re-sent delivery | request dedupe + entity memo |
| Duplicate / out-of-order webhook | webhook-id + event id dedupe; state machine ignores stale transitions |
| Relay disconnect | auto-reconnect with backoff; unacked items return after 30 s |
| Process crash | orchestrator resumes; effects idempotent; versions restarted by the supervisor |
| GitHub down | queue repo actions; continue locally; sync later |

## 19. Build plan for today (no model access yet)

Use a `scripted` model provider (recorded responses per stage) so the full pipeline runs end to end.

| Step | Work | Acceptance |
|---|---|---|
| S1 | World profiler + practice shape probing + schema map | profile built for the Halden world from saved notes |
| S2 | Mold schema + validator + rule engine (DSL) + calc registry | Halden rules R1–R12 expressed as mold rules + calcs; all Halden tests pass through the engine |
| S3 | Kernel guards, roles → tools, generic gather/extract/decide/execute, schedule + webhook handlers | guard tests; two synthetic test-fixture clients run full fake shifts |
| S4 | Orchestrator state machine, budgets, fallbacks, model router (scripted + OpenAI-compatible + Anthropic + SimHours) | one synthetic order runs end to end with scripted models |
| S5 | Agents with JSON schemas: intake, discovery, mold writer, critic, planner, builder loop, examiner | scripted run produces mold, issues, pack, holdouts in bot repos |
| S6 | Gate (fake world, k-repeats, mutants) + deployer + change-diff classifier | param change ships as a data release; structural change rebuilds only affected calcs |
| S7 | Evidence generators | ledger/RESULTS/RELEASES regenerate identically |
| Later today | Real models plugged in; rehearsal; Friday run 1 | go/no-go report |
| Saturday | Rebuild Halden Trail through the agents (its product repo); container; DESIGN/CLAIMS/README | — |

---

## 20. Prompt for Claude Code

Paste this into Claude Code after committing this file as docs/FACTORY_DESIGN.md:

```
Read docs/FACTORY_DESIGN.md in full. It is the target architecture for the general delivery factory.
Model API access comes later today; until then use the "scripted" model provider described in it.

Work through section 19, steps S1 to S7, in order. For each step:
1. Show me a short plan (files to add/change, interfaces, tests) and wait for my OK.
2. Implement it with tests. Keep the kernel domain-agnostic: no client-specific words, tools,
   numbers or rules in the kernel. Halden logic must live only in its mold and pack.
3. Run the full test suite, commit with a clear message, and report: what was built, test counts,
   what is still stubbed, and any deviation from the spec with the reason.

Constraints:
- Do not restart the front door if a Sim Hours run is active. Do not start a run.
- Never print or commit secrets. Product and checks repos go through the bot (BOT_GITHUB_*).
- Do not write any Friday-client rules, thresholds or replies. If notes/friday_preview.md exists,
  use it only to check that the kernel supports that kind of delivery, tool pattern, webhook or job,
  and add the GENERIC capability if not.
- Prefer simple, tested code over clever code. Where the spec is ambiguous, choose the safer option
  and write the decision in docs/DECISIONS.md.
```
