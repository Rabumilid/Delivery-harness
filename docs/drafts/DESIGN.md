# DESIGN (DRAFT, 2026-12-19, not final)

A general delivery factory for Sim Hours (Factory contract v1). One harness takes an unknown client's
order, interviews the client's people, writes a declarative **mold**, generates only the
client-specific code (a **domain pack**), checks it with independent holdout checks, and runs it behind
a domain-agnostic **runtime kernel** that enforces every safety rule itself.

## 1. Two layers

| Layer | Where | Written by | What it does |
|---|---|---|---|
| Runtime kernel | `harness/kernel/` | harness (tested, domain-agnostic) | gather reads, extract facts, decide (rule engine over the mold), guard, execute, approvals, webhooks, schedule jobs, retry queue, decision memo, event log |
| Domain pack | product repo: `mold.yaml`, `pack/` | the factory's agents, per client | rules and parameters (data), calcs, reply templates, schedule-job handlers |

No client word, tool name, number or rule is in the kernel or factory code: a lint test enforces it
(`tests/test_profiler.py::test_kernel_and_factory_have_no_client_words`).

## 2. Discovery and molds

- World profiler (`harness/factory/profile/`): reads the world's tools and view, classifies each tool
  (read/write, money, irreversible, roles), records the client time zone and delivery deadline.
- Discovery (`harness/factory/agents/discovery.py`): one model call writes requirements and an
  interview plan; topic ownership from each persona's "Responsible for" text; suggested question first,
  then owned topics, follow-ups, a closing question; repeats stop a topic; budget kept for change orders.
- Mold writer (`molding.py`, `molding_sections.py`): two sections (frame, then rules + calcs), each
  validated and repaired once; gaps become marked defaults with a reason, never a silent guess.
  Model output shapes are normalised in code (`shapes.py`, `manifest_gen.py`) before the deterministic
  critic (`critic.py`) checks references, reachability, money wiring and fact intent.

## 3. Build and traceability

- Planner (`planner.py`, no model): one GitHub issue per calc, template set and schedule job.
- Builder (`builder.py`): one issue at a time, model returns code as text; the harness checks it
  (standard library only, no file/network access), writes it under `pack/`, runs its unit tests without
  secrets in the environment; two failures escalate one model tier; still failing → a hand-off stub.
- Every commit: `Refs #<issue> · run <run> · stage <stage> · ledger <id>`, authored by the bot identity;
  releases are tagged (`harness/factory/gitprovider.py`).
- Change orders: mold diff → change class param / rule / code (`change_class.py`); param and rule
  changes are data releases (nothing rebuilt); code changes rebuild only items whose inputs changed.

## 4. Checks and gate

- Examiner (`examiner.py`, `examiner_rows.py`): sees the mold only, never the code; one rule per call;
  compact test-case rows compiled by the gate into scenarios; derived boundary checks (just inside /
  outside each limit) and kernel checks (duplicate, re-send under a new id, injection text, read 503).
  Its provider/maker must differ from the builder's (enforced in the router, also under fallback).
- Checks live in a separate checks repo; the builder only ever sees failing rule ids.
- Gate (`harness/factory/gate.py`, no model): runs the pack through the real kernel against a fake
  world; safety/money checks k=5 times and must all pass; functional pass rate ≥ 0.8; mutation testing
  on passing versions (`harness/factory/mutation.py`) records which checks kill which planted bug.

## 5. Deployment and traffic

- Each version is its own process; health check; atomic router switch; the old version drains;
  every delivery is attributed to a version (`harness/factory/deployer.py`, `harness/router.py`).
- Release fallback: if the gate is not green near the time limit, the best version that passed every
  safety check; if none, the kernel safe pack (hand-off only, no money). A run never expires unreleased.
- Run-active lock: no front-door restart while a run is active; fixes ship as router-switched versions.

## 6. Routing and cost

- Model registry and routing per stage with written reasons (`config/models.yaml`, `config/routing.yaml`);
  token buckets, 429 backoff, circuit breakers, fallbacks, per-call cost caps, run budget with
  70/90/100 % rules, OpenRouter weekly ceiling with a reserve, kill switch file.
- Every model call and stage run is in the ledger; `scripts/evidence.py` generates RESULTS.md with cost
  and time per stage, per order and per delivery, and each routing change with its measured effect.

## 7. Known limits (see CLAIMS.md)

Generated products have not yet passed the gate end to end on the invented box-subscription world;
every failed rehearsal released the safe pack, with zero duplicate effects and every delivery answered.
