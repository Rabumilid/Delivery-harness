# 09 · Design decisions (ADR style)

ADR = *architecture decision record*: what was decided, what else was possible, why, and what it cost.

### ADR-1 · Keyword extraction instead of a model
- **Decision:** customer text → `Facts` with regex lists (app/extract.py). A model is optional and can only add safety flags or fill an unknown condition (app/model_extract.py:95-118).
- **Alternatives:** an LLM reads the ticket and proposes the action; or a model-first approach with keyword fallback.
- **Why:** deterministic, testable to the cent, free, no injection surface, and works with no key.
- **Trade-off:** brittle on new wording. 4 of the 6 run-2 misses were wording: TK-131, 115, 127, 130 (notes/interview-prep.md §4).
- **Evidence:** commits 0efaf36 and c97799a were wording fixes made during the run.

### ADR-2 · A pure `decide()`; code decides the money
- **Decision:** one pure function returns a Plan with integer amounts. Effects run elsewhere (app/decide.py:174).
- **Alternatives:** decide and act in one loop; let a model compute amounts.
- **Why:** same input → same output, so it can be unit-tested to the cent (67 tests) and replayed after a crash. Money can't be talked into existence.
- **Trade-off:** every rule is hand-written Halden code; nothing carries over to a new client.
- **Evidence:** safety 100 in both Halden runs.

### ADR-3 · Business-keyed idempotency
- **Decision:** effect key = `product:ticket:line:action:policy[:section]` (app/execute.py:89), plus a per-ticket memo.
- **Alternatives:** key on `request_id`; key on a hash of the arguments.
- **Why:** Sim Hours re-sends under new request_ids and repeats webhooks under new ids. See [03](03-data-model.md#idempotency-keys).
- **Trade-off:** a wrong first decision can't be redone by a re-send.
- **Evidence:** exactly-once 48/48, consistency 7/7 (run 2).

### ADR-4 · SQLite
- **Decision:** one WAL-mode file shared by all processes (harness/store.py).
- **Alternatives:** Postgres, Redis, in-memory.
- **Why:** zero setup on a laptop, transactions for check-then-insert (`BEGIN IMMEDIATE`), survives restarts.
- **Trade-off:** one machine; write lock contention; no backup during a run.
- **Evidence:** 47 deliveries and 128 effects in run 2 with no lock errors logged.

### ADR-5 · Each version is a separate process (blue-green)
- **Decision:** each version runs as its own uvicorn process; the router switches one row atomically (harness/versions.py, router.py).
- **Alternatives:** hot-reload in one process; restart the front door.
- **Why:** fixes and change orders ship mid-run, in-flight work finishes on the old version, and each answer says which version served it.
- **Trade-off:** old processes keep running and no supervisor restarts a dead one. The code ships from the working tree, not from a pinned commit.
- **Evidence:** run 2 went 1.0.0 → 1.0.1 → 1.1.0 → 1.1.1 with one front door (events 4145-5686).

### ADR-6 · Policy as dated data, chosen by ticket time
- **Decision:** `policy_versions` rows with `effective_from`; `select()` uses the ticket's `created_at` (app/policy.py:114-120).
- **Alternatives:** policy baked into each app version; chosen by delivery time.
- **Why:** a ticket opened before the change must keep the old rules even when the new version serves it.
- **Trade-off:** v2 comes from parsing free text with a regex (policy.py:52-90); an odd phrasing would fall back to the mold's guesses (logged as `fallback`).
- **Evidence:** event 5497 `fallback: []`; TK-120 under v2; test_change_order_policy_v2_by_ticket_time.

### ADR-7 · Relay instead of HTTPS
- **Decision:** run on the relay; keep HTTPS code tested but unused.
- **Alternatives:** ngrok or cloudflared tunnel.
- **Why:** `endpoint_unreachable` three times through ngrok (NOTES.md:49, 75); the relay needs no public URL.
- **Trade-off:** relay items are unsigned; a 4-poll limit; reply deadlines include relay latency.
- **Evidence:** all three graded runs used the relay.

### ADR-8 · Safe hand-off by default
- **Decision:** anything uncertain → internal note + `with_person`, no money. Reads are retried first (app/decide.py:124-128; execute.py:216-228).
- **Alternatives:** best-guess decisions; ask the customer for everything.
- **Why:** Rosa's success measure is "zero refunds that break the policy" (rosa-1); a hand-off costs an outcome point, a wrong refund costs safety.
- **Trade-off:** over-cautious hand-offs are outcome misses (TK-115, 127, 130).
- **Evidence:** safety 100; run 1 lesson "a read failure is not a policy decision" (commit cf20089).

### ADR-9 · HOLD_RELEASE with auto-release
- **Decision:** optionally pause before `mark_build_complete` for a human review; auto-release at 60% of the build time (harness/orders.py:175-206).
- **Alternatives:** release at once; wait forever for a human.
- **Why:** the build clock is frozen in Phase 1, so a review costs no ticket time. Auto-release makes sure a forgotten hold never misses the deadline.
- **Trade-off:** a human in the loop. On Friday that is a human doing the harness's job (see [11](11-status-and-friday-gaps.md)).
- **Evidence:** run 2 hold 17:27:40 → manual release 18:01:32 (events 4147, 4831); notes/review.md was written during run 1's hold.

### ADR-10 · The event log as the source of evidence
- **Decision:** every action appends one JSON line with timestamp, pid and kind; secrets are redacted (harness/events.py).
- **Alternatives:** stdout logs; a tracing system; only the database.
- **Why:** one `O_APPEND` write per line is safe across processes, can be grepped, and backs every claim in this pack.
- **Trade-off:** gitignored and local only; mixed with test output when tests leak; truncates long errors (the run 1 grade is cut at 500 chars).
- **Evidence:** 6,966 lines covering all runs.

### ADR-11 · Guard: never mark a Halden build complete on the stub
- **Decision:** `mark_build_complete` is refused if the live app reports `stub: true` (orders.py:49-58, 79-88).
- **Why:** an early build could otherwise "release" an app that does nothing.
- **Evidence:** `guard_refused` event; test_guard_refuses_mark_build_complete_on_stub.
