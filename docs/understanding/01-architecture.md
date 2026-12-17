# 01 · Architecture

Every part of the system, what it does, and how sure we are that it works. Terms are explained in [12-glossary.md](12-glossary.md).

## Components

| Component | Job | Files | In → Out | Depends on | Status |
|---|---|---|---|---|---|
| **Front door (MCP server)** | Serves the 4 contract tools | harness/front_door.py:42-198, 525-532 | JSON-RPC tool calls → tool results | store, orders, router | VERIFIED LIVE: run 2, e.g. `deliver` TK-118 (relay item `msg_8fb1b872e59a916a991ae0fa`) |
| **Auth / signature** | Checks Standard Webhooks headers (or the brief's bearer + HMAC), answers `webhook-challenge` | front_door.py:238-286, 321-394 | headers + body → ok / 401 | `standardwebhooks` library, `SIMHOURS_SECRET` | TESTED LOCALLY (test_front_door.py, 14 tests). Not exercised live: the runs used the relay, whose items are unsigned (notes/factory_contract_v1.md:56) |
| **Relay client and pollers** | 3 pollers call `endpoint_inbox_next`, ack, handle, `endpoint_reply` | harness/relay.py:20, 80-213 | inbox items → replies | world.WorldClient | VERIFIED LIVE: runs 1 and 2 (136 `relay_item` events) |
| **Request dedupe store** | One row per `request_id`; a repeat gets the stored answer | store.py:157-205; front_door.py:157-168 | request_id → new / pending / done | SQLite | VERIFIED LIVE: grade "exactly_once 48/48" (notes/last_grade.json) |
| **Webhook-id dedupe** | First JSON-RPC result per `webhook-id` (HTTPS) or `relay:<message_id>` (relay) is stored and replayed | front_door.py:461-508; relay.py:136-154 | id → replay | `messages` table | TESTED LOCALLY (test_repeated_webhook_id_is_never_acted_on_twice) |
| **Router** | product_id → live (version, port); atomic switch; forwards `/deliver` | harness/router.py:12-36 | delivery → app answer + `served_by_version` | `routes` table | VERIFIED LIVE: run 2 switch 1.0.1→1.1.0 (events.jsonl line 5505) |
| **Version manager** | Starts each version as a separate uvicorn process on its own port; health check | harness/versions.py:41-92 | (product, version) → port | `versions` table | VERIFIED LIVE: run 2 used 1.0.0@8710, 1.0.1@8711, 1.1.0@8712, 1.1.1@8713 (`versions` table) |
| **Order pipeline** | new_product and change flows, review hold, guard | harness/orders.py:99-259 | order row → state changes, world calls | discovery, versions, router, world | VERIFIED LIVE: `mark_build_complete` line 4837, `report_change_live` line 5523 |
| **Discovery** | `view`, `ask_person`, `policy_list`, `policy_read` | harness/discovery.py | world → conversations/*.jsonl, notes/policy/ | world client | VERIFIED LIVE: 25 questions in run 2 (conversations/runs/run2-halden-order-1.jsonl) |
| **Mold** | R1-R12 as data with source and a default flag; policy v1 numbers | mold/halden-trail.yaml | read by app/policy.py:41-49 | — | VERIFIED LIVE as data (v1 numbers used on every run 2 decision) |
| **World client** | MCP client to the world; retries transient errors with the same args; unwraps `{ok,data}` | harness/world.py:45-176 | tool + args → result / WorldError | `mcp` SDK | VERIFIED LIVE (5,417 `world_call` events) |
| **App server** | `/health`, `/deliver` by kind | app/server.py:23-56 | delivery → {status, summary} | execute | VERIFIED LIVE |
| **Extraction** | Customer text → `Facts` by keywords (optional model labels) | app/extract.py:74-122; app/model_extract.py | text → Facts | — | Keywords VERIFIED LIVE (TK-108 `injury:\bburn`). Model path: TESTED LOCALLY only |
| **Policy versions** | v1 from the mold, v2 parsed from the change text; chosen by ticket time | app/policy.py:45-120 | product, time → Policy | mold, `policy_versions` | VERIFIED LIVE: TK-120 decided under v2 (approval ap_2, 17200) |
| **decide()** | Pure function: facts + order + policy → Plan | app/decide.py:174-379 | → Plan (effects, clauses) | none (pure) | VERIFIED LIVE (40 decisions in run 2, `decisions` table) |
| **Executor** | Memo per ticket, keyed effects, approvals, retries, hand-offs | app/execute.py:56-390 | Plan → world calls | worldapi, store | VERIFIED LIVE |
| **Webhook handling** | Dedupe by webhook-id AND event id; forward to the app as an internal delivery | harness/webhooks.py:20-82 | envelope → app call | router | VERIFIED LIVE: duplicate ap_1 stopped (line 4933, `new:false`) |
| **Schedule jobs** | `schedule.daily_summary`, `schedule.retry_sweep`; read-only | app/execute.py:402-434 | kind → summary | store | TESTED LOCALLY (test_schedule_jobs_no_money). The contract check **rejected** `schedule-1` before this existed (line 1625) |
| **Event log** | Append-only JSON lines, secrets redacted | harness/events.py:20-43 | fields → events.jsonl | — | VERIFIED LIVE (all citations here) |
| **Tests and fake world** | 130 tests; fake world, Halden services and relay | tests/, fake_world/ | — | — | TESTED LOCALLY. See [08](08-testing-and-verification.md) |
| **Code generation (stage loop)** | Would write the product per order | — | — | — | PLANNED, NOT BUILT |

## Deployment picture

```mermaid
flowchart TB
  subgraph Laptop["Your laptop (Linux)"]
    FD["Front door :8700<br/>uvicorn harness.front_door:app<br/>+ 3 relay pollers"]
    A0["app 1.0.0 :8710"]
    A1["app 1.0.1 :8711"]
    A2["app 1.1.0 :8712"]
    A3["app 1.1.1 :8713"]
    DB[(var/harness.db, WAL)]
    EV[[events.jsonl]]
    LOCK[var/run-active.lock]
  end
  RELAY["Sim Hours relay<br/>SIMHOURS_RELAY_URL"]
  WORLD["Halden world MCP<br/>world.mcp_url"]
  FD -- outbound HTTPS long-poll --> RELAY
  FD & A0 & A1 & A2 & A3 -- outbound HTTPS --> WORLD
  FD --> DB
  A0 & A1 & A2 & A3 --> DB
```

- **No inbound port is exposed.** The relay is outbound only. ngrok was removed in dabf61b.
- **Processes.** One front door (`scripts/run_front_door.sh`), plus one app process per version. Versions start with `start_new_session=True`, so they outlive a door restart (harness/versions.py:53-58). `scripts/redeploy.py` starts the next patch version from a separate short-lived process (run 2: pid 357474 for 1.0.1, line 5319).
- **SQLite.** One file, `var/harness.db`, shared by the door and every app process. WAL mode, `BEGIN IMMEDIATE` writes (harness/store.py:61-91). `var/run1-backup/` holds run 1's copy.
- **.env variable names.** `SIMHOURS_RELAY_URL`, `SIMHOURS_RELAY_KEY`, `SIMHOURS_SECRET` / `SIMHOURS_SIGNING_SECRET`, `MODEL_API_KEY`, `REPO_URL`, `FRONT_DOOR_PORT`, `HOLD_RELEASE`, `HOLD_AUTO_FRACTION`, `DELIVER_BUDGET_S`, `RESPONSE_MODE`, `APP_BASE_PORT`, `PUBLIC_URL`, `ALLOW_HTTP_WORLD`, `APP_IS_STUB`, `APP_TEST_HOOKS`, `EXTRACT_MODEL` (harness/config.py; .env.example).

## Where the boundary is: harness vs product app

| | Harness (`harness/`) | Product app (`app/`) |
|---|---|---|
| Knows about | Sim Hours, the contract, orders, versions, routes, relay | Halden Trail: tickets, orders, R1-R12 |
| Lifetime | One process for the whole run; never restarted mid-run | One process per version; many per run |
| Changes during a run | Never (run lock, harness/config.py:82-91) | A new version behind the router (scripts/redeploy.py) |

**Why split them this way.** Product fixes can ship mid-run without dropping the relay connection or in-flight work. Each delivery records which version served it (router.py:35). The same door could serve another client's product.

**Where the split leaks today.** The app imports `harness.store`, `harness.events` and `harness.world` (app/execute.py:21-22), so the two share one database file. `harness/orders.py:230-234` imports `app.policy` to save policy v2. That is product knowledge sitting inside the harness.
