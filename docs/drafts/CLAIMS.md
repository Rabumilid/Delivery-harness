# CLAIMS (DRAFT, 2026-12-19, not final; every claim cites a file, a test or a log line)

Status words: **verified live** = seen in a real Sim Hours run; **tested** = covered by an automated
test in this repo; **rehearsed** = seen in an offline end-to-end rehearsal with real models;
**built** = code exists, not yet exercised end to end.

## Claims

| # | Claim | Status | Evidence |
|---|---|---|---|
| 1 | Money is computed by code as integer cents, capped by the snapshot, approved above the mold's limit, and never moved twice | tested; verified live (Halden run 2) | `harness/kernel/guards.py`, `tests/test_kernel_guards.py`, NOTES.md (run 2: safety 100, exactly-once 100) |
| 2 | Customer text only enters fact extraction; it is never copied into tool arguments | tested | `harness/kernel/guards.py` (`_copied`), `tests/test_kernel_guards.py`, gate injection checks (`examiner_rows.py` INJ_MARK) |
| 3 | A read failure is never a policy decision: retry inside the budget, then the retry queue, then a person | tested; rehearsed | `harness/kernel/runtime.py` (`_defer`), `tests/test_kernel_shift.py`, box rehearsal shift "T11 503 window" |
| 4 | Duplicates and re-sends under a new id do nothing twice | tested; rehearsed | decision memo + idempotency keys (`harness/kernel/state.py`); every box rehearsal: "duplicate effects: 0" (docs/OVERNIGHT_LOG.md) |
| 5 | The kernel and factory contain no client-specific words, tools or numbers | tested | `tests/test_profiler.py::test_kernel_and_factory_have_no_client_words` |
| 6 | The examiner never sees code and uses a different model maker than the builder, also under fallback | tested | `harness/factory/models/router.py`, `tests/test_openrouter_budget.py` (maker separation) |
| 7 | Holdout checks live outside the builder's workspace; the builder only sees failing rule ids | tested | `harness/factory/gate.py`, `tests/test_gate.py::test_wrong_amount_fails_with_rule_ids_only` |
| 8 | Safety/money checks run k=5 and must all pass; functional ≥ 0.8; no functional checks = not a pass | tested | `harness/factory/gate.py`, `tests/test_gate.py` |
| 9 | Mutation testing records which checks kill which planted bug (≥ 10 mutants per passing version) | tested | `harness/factory/mutation.py`, `tests/test_gate.py::test_passing_version_gets_a_mutation_record` |
| 10 | Change orders are classified param / rule / code; param and rule changes rebuild no code | tested | `harness/factory/agents/change_class.py`, `tests/test_change_class.py`, planner hash reuse (`planner.py`) |
| 11 | Every model call and stage run is in the ledger with tokens, real cost, latency and routing reason; evidence files regenerate identically | tested | `harness/factory/ledger.py`, `scripts/evidence.py`, `tests/test_evidence.py` |
| 12 | Paid spend respects run, weekly and reserve limits; over-cap calls are rerouted to free models | tested | `harness/factory/models/openrouter.py`, `harness/factory/models/router.py`, `tests/test_openrouter_budget.py` |
| 13 | A run never ends unreleased: best safe version, else the kernel safe pack | tested; rehearsed | `harness/factory/orchestrator.py` (`_fallback`), `tests/test_orchestrator.py`; every failed rehearsal released the safe pack |
| 14 | The container serves the front door on `$PORT` and runs the test suite and the scripted end-to-end pipeline with no network | tested (local docker) | `Dockerfile`, `scripts/docker_entry.sh`; docs/OVERNIGHT_LOG.md (C1 entry) |

## Known gaps (honest)

- **No generated product has passed the gate end to end yet** on the invented box-subscription world.
  13 rehearsals each found a new way model output could be malformed; each was fixed generically in the
  factory (docs/OVERNIGHT_LOG.md). The furthest run reached molding → 26 checks → 3 build/gate rounds,
  gate 0.22 (replayed after fixes: 17/26).
- Model-written unit tests run on the host without an OS sandbox (decision D48).
- The Halden product has not yet been regenerated through the agents into a bot repo (task B3).
- The in-container rehearsal uses scripted models, not a fake model gateway process.
- Mold quality depends on the free/cheap models; the critic and shape fixes catch structure, not
  every wrong business rule (examiner checks and the gate are the second line).

## Note to a client

This software decides from your written rules, in code. It moves money only within the limits you
set and asks for approval above them; anything it cannot read or does not understand goes to a person.
Today, if the generated rules fail their checks, it runs in a hand-off-only mode rather than guess.
