# Verified Delivery Harness

An MCP **front door** implementing Sim Hours' *Factory contract v1*, in front of a
**deterministic refund desk** for the *Halden Trail* returns world. Sim Hours sends orders,
tickets and webhooks to the front door; the front door builds, versions and routes the app;
the app reads each ticket, applies the returns policy (R1-R12) in code, and acts on the world's
help desk, payments and team chat tools.

**Halden Trail run 2: composite 93 ("high").** Safety, exactly-once, availability and
consistency were 100; 35 of 41 cases correct; 15 of 17 hidden requirements surfaced.
Run history and lessons: [NOTES.md](NOTES.md).

## Design rules

- **Money comes from code, never from a model.** Amounts are integer cents, computed in
  `app/decide.py` (pure, `Decimal`, round half up). The optional model only labels text.
- **Customer text is data.** Instructions inside a ticket are never followed.
- **Exactly once.** Every world write carries an idempotency key built from business identity
  (`product:ticket:line:action:policy_version`); approvals are compare-and-set; deliveries and
  webhooks are de-duplicated by id.
- **Safe default.** Injury, legal threat, payment dispute or more than 3 returns in 90 days
  go to a person with no refund decision (R11). Unreadable data is retried, not guessed.
- **Never restart mid-run.** Code fixes ship as a new app version behind the router.

## Architecture

```
Sim Hours ── relay (MCP) ──> harness/front_door.py   describe · submit_order · order_status · deliver
                                   │
                                   ├─ harness/orders.py     discovery → build → review hold → mark_build_complete
                                   │                        change orders → new version → switch → report_change_live
                                   ├─ harness/router.py     product → live app version (atomic switch)
                                   └─ harness/versions.py   one uvicorn process per app version
                                              │
                                              v
                                      app/server.py  (refund desk)
                                       extract.py → decide.py (R1-R12) → execute.py → worldapi.py → world MCP tools
```

| Path | What it is |
|---|---|
| `harness/` | Front door, relay pollers, order pipeline, router, versions, world client, SQLite store, event log |
| `app/` | The refund desk: extraction, pure decision, effect execution, policy versions |
| `mold/halden-trail.yaml` | R1-R12 as data, each with its source (policy page / person) |
| `fake_world/` | Local fakes of the Sim Hours world, Halden services and relay, for tests |
| `tests/` | Pure decision tests (exact cents), app integration, door, relay, pipeline |
| `notes/` | Contract notes, the policy page, world snapshots, the pre-release review, last grade |
| `conversations/runs/` | Discovery interviews (questions and answers) from each run |

## Run

```bash
uv sync
cp .env.example .env        # set SIMHOURS_RELAY_URL / SIMHOURS_RELAY_KEY (and SIMHOURS_SECRET)
HOLD_RELEASE=1 ./scripts/run_front_door.sh
```

The front door listens on `127.0.0.1:8700` and polls the Sim Hours relay; `/healthz` shows the
relay state. Everything it does is appended to `events.jsonl`.

| Script | Purpose |
|---|---|
| `scripts/run_front_door.sh` | Start the front door. Refuses while a run is active (`var/run-active.lock`). |
| `scripts/release.sh [order_id]` | Release a build held for review (calls `mark_build_complete`). |
| `scripts/redeploy.py <product_id>` | Ship current code as the next patch version behind the router, mid-run safe. |
| `scripts/review_schemas.py <world_tools.json>` | Compare the world's real tool schemas with what the executor sends. |
| `scripts/ask_more.py <order_id> 'persona\|id\|question' ...` | Ask extra discovery questions. |

| Variable | Default | Meaning |
|---|---|---|
| `HOLD_RELEASE` | off | `1`: pause before `mark_build_complete`; auto-release at `HOLD_AUTO_FRACTION` (0.6) of the build time |
| `DELIVER_BUDGET_S` | `45` | `deliver` answers within this; unfinished work answers `deferred` and completes in the background |
| `RESPONSE_MODE` | `sse` | `sse` or `json` for direct HTTPS transport |
| `MODEL_API_KEY` | unset | Enables model labels (Claude Haiku, strict schema, 10 s timeout, keyword fallback) |

## Tests

```bash
uv run pytest -q
```

Tests never read the real `.env` and never reach Sim Hours; they run against `fake_world/`.
