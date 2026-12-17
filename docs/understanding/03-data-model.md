# 03 · Data model

All state lives in one SQLite file, `var/harness.db`. The schema is at harness/store.py:12-55. The front door and every app process open their own connections (WAL mode, `BEGIN IMMEDIATE` for writes, store.py:61-91). Row counts after run 2 are from `var/harness.db`.

## Tables

| Table | Key | Main columns | Written by | Read by | Rows |
|---|---|---|---|---|---|
| `orders` | `order_id` | run_id, kind, product_id, client_name, request_text, world_json, virtual_now, state, stage, note, release_json, transport | `submit_order` (store.py:109-124); pipeline `update_order` (store.py:138-144) | `order_status`, pipeline, `world_for` (app/worldapi.py:274-280), `secret_for` (webhooks.py:44-49) | 2 |
| `deliveries` | `request_id` | product_id, kind, virtual_now, payload_json, state, response_json, version, bg, final_json | `claim_delivery`, `finish_delivery`, `record_final` (store.py:157-196) | `deliver` repeats, startup recovery (store.py:198-205) | 47 |
| `messages` | `webhook_id` (HTTPS) or `relay:<message_id>` | state, rpc_method, tool, status, rpc_json | `claim_message`, `finish_message` (store.py:221-243) | replay (front_door.py:461-484; relay.py:136-143) | 73 |
| `world_events` | `event_key` | webhook_ids, product_id, type, envelope_json, source, done_json | `record_world_event` (store.py:258-273) | — (audit) | 23 |
| `world_webhook_ids` | `webhook_id` | event_key | same | duplicate check | — |
| `decisions` | `ticket_key` = `product:ticket` | policy_version, state, status, summary, plan_json, facts_json | `_claim`, `_save` (app/execute.py:56-78) | memo answer, resume, schedule jobs | 40 |
| `effects` | `idem_key` | ticket_key, action, args_json, state, result_json | `run_effect` (execute.py:91-135) | skip if done (execute.py:91-93) | 128 |
| `approvals` | `approval_id` (from the world) | ticket_key, line_id, amount, after_json, state, decision | `_execute` (execute.py:336-341); `handle_approval` (execute.py:365-368) | `handle_approval` | 5 |
| `policy_versions` | (product_id, version) | effective_from, params_json, source | `save_v2` (app/policy.py:93-100) | `versions_for` (policy.py:103-111) | 1 (v2) |
| `routes` | `product_id` | version, port, order_id, updated | `router.switch` (router.py:17-26) | `deliver`, webhooks, pipeline | 1 |
| `versions` | (product_id, version) | port, pid, status, started | `versions.start/stop` (versions.py:41-87) | `free_port`, reuse check | 4 |

## State machines

**Delivery (door dedupe)**
```mermaid
stateDiagram-v2
  [*] --> pending: claim_delivery (new request_id)
  pending --> done: finish_delivery (handled / deferred / rejected)
  pending --> [*]: forward failed (release_delivery) or door restart (row deleted)
  pending --> pending: claim taken over after 150 s (stale owner)
  done --> done: repeat → stored answer
  note right of done: bg=1 and final_json NULL → resumed at door start
```

**Order** (store.py:121 starts at `queued`; orders.py sets the rest)
```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> discovering: real world (orders.py:155)
  queued --> building: synthetic world
  discovering --> building
  building --> testing: label only (orders.py:167)
  testing --> deploying
  deploying --> live: routed + mark_build_complete
  deploying --> failed: guard refused / error
  state "stage = review_hold" as hold
  deploying --> hold: HOLD_RELEASE=1
  hold --> live
```
A change order goes `building (wait_base)` → `testing` → `deploying` → `live`, or `failed` if there is no live base or `report_change_live` errors (orders.py:215-259).

**Ticket decision memo** (app/execute.py:56-71, 184-350)
```mermaid
stateDiagram-v2
  [*] --> deciding: first delivery of the ticket
  deciding --> executing: plan saved
  deciding --> retry: read failed (ReadFailed)
  retry --> deciding: retry after 20 s
  executing --> done: effects ran (solved / waiting / with_person)
  executing --> awaiting_approval: approval requested
  awaiting_approval --> done: approval.decided
  deciding --> deciding: stale > 150 s → resume
  executing --> executing: stale > 150 s → resume stored plan
```

**Approval** (execute.py:336-390)
```mermaid
stateDiagram-v2
  [*] --> pending: request_approval succeeded
  pending --> decided_approved: first approval.decided approved → run after-effects
  pending --> decided_rejected: first approval.decided rejected → note + with_person
  decided_approved --> decided_approved: duplicate → "already processed"
```
There is no `paid` state. `refund.settled` is only logged (execute.py:393-397) and is not linked back to the approval.

## Idempotency keys

| Where | Format | Example (from run 2) |
|---|---|---|
| Door delivery | `request_id` as sent | `TK-118`, `again-TK-101` |
| Order | `order_id` | `halden-change-1` |
| HTTPS message | `webhook-id` header | `msg_…` |
| Relay message | `relay:<message_id>` | `relay:msg_8fb1b872e59a916a991ae0fa` |
| World event | `approval.decided:<approval_id>`, `refund.settled:<refund_id>`, else `webhook:<id>` (webhooks.py:20-31) | `approval.decided:ap_1` |
| Internal delivery to the app | `event:<event_key>` (webhooks.py:67) | `event:approval.decided:ap_1` |
| Ticket memo | `<product>:<ticket_id>` | `hrd-halden-order-1:TK-118` |
| Effect, sent to the world as `idempotency_key` | `<product>:<ticket>:<line>:<action>:<policy>[:after/:reject/:fallback/:failure]` (execute.py:89-90) | `hrd-halden-order-1:TK-102:L1:refund:v1:after` |

**Why business identity instead of `request_id`.** Sim Hours re-sends tickets under new `request_id`s at the end of a run (notes/factory_contract_v1.md:46, 66), and webhooks can repeat under a new webhook-id (ibid. :48). A key built from `request_id` would treat a re-send as new work and pay twice. A key built from *what is being done* (this ticket, this line, this action, this policy) is the same however the work arrives. The world honours `idempotency_key` (Sam, sam-idem, conversations/runs/run2-halden-order-1.jsonl), so even a retry after a crash cannot pay twice.

**Watch out.** The policy version is part of the key. If one ticket were decided once under v1 and again under v2, the keys would differ. The memo is what prevents a second decision (execute.py:189-198).
