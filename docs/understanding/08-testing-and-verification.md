# 08 · Testing and verification

**130 tests, all passing** when each file is run on its own (17 Dec 2026). Command: `uv run pytest -q tests/<file>`. The whole suite takes about 6.5 minutes. test_door_changes.py takes 205 s and test_app.py 80 s, because they start real uvicorn processes.

## Inventory: what each group proves and what it does not

| Group (file, count) | Proves | Does NOT prove |
|---|---|---|
| Decision core (test_decide.py, 67) | Exact cents for E1-E10 and live regressions (TK-109, 115, 131, 133, 106); R10 boundary at exactly $250; day 30 vs 31; label fee once; R7 and R12 rounding; injection ignored; uncertain → hand-off; v2 amounts | That extraction reads *real* customer wording well (TK-127 "arrived bent" and TK-130 "got a hole" still fail). No direct R6 cap test |
| Model extraction (test_model_extract.py, 10) | Safety flags are OR'd; a disagreement → unknown; no amount or action in the schema; no key → no call; a model error falls back | That the real model labels well (always mocked). That a model ran in any run (*unverified*: see below) |
| App end to end (test_app.py, 7) | Door → router → app process → fake world: re-send and parallel duplicate, injection, out of stock → refund, approval + duplicate event, rejection, 503 then success, change order (v1/v2 by ticket time, 1.1.0, `report_change_live`, one `front_door_start`) | Behaviour against the real world's shapes (see "faithfulness") |
| Front door auth (test_front_door.py, 14) | Standard Webhooks ok / tampered / wrong key / stale; matches the library's example; legacy form; challenge; contract round trip | That Sim Hours' own HTTPS requests pass (never seen live) |
| Door behaviour (test_door_changes.py, 12) | JSON and SSE modes; 45 s budget → deferred → background finish; stub guard; discovery failure doesn't sink the build; payload samples hold no secrets; 503 retry; webhook-id replay; legacy initialize; HTTPS webhook route | Restart in the middle of an effect; app process crash |
| Relay (test_relay.py, 5) | Health, calls, submit_order and status over a fake relay; webhook dedupe; pollers survive `relay_too_many_polls`; webhook args nested | Real relay latency or limits |
| Pipeline (test_pipeline.py, 3) | Contract-check order then change; Halden order discovers then the guard refuses a stub; a synthetic world makes no world calls | That anything is *built*: the pipeline starts existing code |
| Envelope (test_envelope.py, 5), real names (test_worldapi_real_names.py, 4) | `{ok, data:{response}}` unwrap; secret redaction; contract-check tool aliases and status enum; `find_orders` shape | — |
| Hold (test_hold.py, 2), schedule (test_schedule.py, 1) | Build deadline = earliest of phase limit and `expires_at`; `schedule.*` jobs move no money | — |

## The fake world and the shift replay

- **fake_world/halden.py**: in-memory help desk, payments and team chat. It honours idempotency keys (`_once`, :43-50), can fail the next N calls with 503 (`/admin/fail`, :36-41), and knows out-of-stock lines.
- **fake_world/server.py**: the world's MCP server: `view`, `ask_person`, `policy_*`, `mark_build_complete`, `report_change_live`, plus `FAKE_503_FIRST` HTTP-level 503s and admin routes to seed and inspect.
- **fake_world/relay.py**: inbox, ack and reply, so relay tests need no network.
- **Shift replay**: `test_change_order_policy_v2_by_ticket_time` (tests/test_app.py:208-243, commit 6bc57ca) replays the change-order story: 172.00 approval under the $150 limit, T-PRE still on v1, the 167.20 late credit, `report_change_live`, and no door restart.

**How faithful the fake is.**
- It does **not** wrap replies in `{ok, data:{response}}`.
- Its order lines are a **list**; the real world sends a map `{"L1": {...}}`.
- Its help-desk tools take `body`; the real ones take `text` (fake_world/halden.py:71-79 vs notes/worlds/halden-order-1/world_tools.json).
- It does not send webhooks on its own (tests push them).
- It has none of the real 40 tickets' wording.

The first two gaps are exactly what broke run 1 (NOTES.md:144-146). They are covered now by separate unit tests (test_envelope.py; `parse_order` in app/worldapi.py:172-174), but not by the fake. The real tool schemas are saved, and `scripts/review_schemas.py` compares them with the executor (notes/review.md:27-49).

## Honest gaps against the Friday rubric

| Rubric expectation | State | Evidence |
|---|---|---|
| An examiner on a different model checks the work | **No.** No examiner exists. No model runs anywhere in the build | no such code in harness/ or app/ |
| Checks in a separate repo the builder cannot edit | **No.** Tests live in this repo, written by the same Claude Code session that wrote the app | tests/ |
| Planted-bug (mutation) results | **None.** Never run | — |
| Money checks repeated | **Yes, but weak.** 10 money tests run 5 times each (`REPEAT = range(5)`, tests/test_decide.py:19). `decide()` is deterministic, so repeating shows determinism, not robustness | tests/test_decide.py:39-165 |
| A gate: tests must pass before release / switch | **No.** The order goes "testing" → "deploying" with nothing run (harness/orders.py:166-167, 235-236). The 16 Dec pre-release check was manual (notes/review.md:94, "121 passed") | — |
| Holdout cases (not seen while building) | **No.** Every test case was written alongside the code; live tickets were turned into regressions after the fact | test_live_TK* |
| Tests isolated from real records | **Partly.** test_worldapi_real_names.py and test_model_extract.py append to the real events.jsonl (lines 1654, 1765, 6967-6970) | tests/test_worldapi_real_names.py:33-36 |

**Was a model used in the runs?** *Unverified.* `.env` holds a non-empty `MODEL_API_KEY` today (last modified 18:52 UTC on 16 Dec, after run 2). A successful model call leaves no trace unless it changes a label, and no `decision` event carries a `model:` signal. The two `model_extract_fallback` events (lines 1654, 1765) are test output ("network down" is the mocked error). The grade's cost axis says "the run used no model gateway", which means Sim Hours' gateway, not a direct API call.
