# 02 · Request lifecycles

Seven paths through the system, each traced with file:line citations. Event numbers are line numbers in events.jsonl. Times are UTC on 16 Dec.

## 1. submit_order (new_product) → mark_build_complete

```mermaid
sequenceDiagram
  participant SH as Sim Hours relay
  participant P as relay poller
  participant FD as front door
  participant OP as orders.run
  participant W as world
  participant V as app 1.0.0
  SH->>P: item kind=call tool=submit_order
  P->>FD: submit_order(...)
  FD->>FD: insert order once, run lock, spawn pipeline
  FD-->>SH: {accepted:true, product_id}
  OP->>W: tools/list + view (snapshot)
  OP->>W: ask_person x N, policy_list, policy_read
  OP->>V: start process, wait for /health
  OP->>OP: router.switch(1.0.0)
  Note over OP: HOLD_RELEASE=1: wait for var/release-<id>.go<br/>or auto-release at 60% of build time
  OP->>W: mark_build_complete(release)
```

1. A poller takes the item and claims `relay:<message_id>` so it is handled once (harness/relay.py:136-141).
2. `submit_order` returns the first answer for a repeated `order_id` (front_door.py:72-74). Otherwise it inserts the order (store.py:109-124), sets `var/run-active.lock` for a real world (front_door.py:88-89) and starts `orders.run` in the background (front_door.py:90).
3. Snapshot: `tools/list` for both tokens plus `view`, saved under notes/worlds/<order_id>/ (harness/world.py:194-237).
4. Discovery asks the people and reads the policy (harness/discovery.py:123-165). If discovery fails, the build continues on defaults (orders.py:162-165).
5. The "building" and "testing" stages are labels only (orders.py:166-167). No code is generated and no tests run.
6. Version 1.0.0 starts (orders.py:169) and is routed (orders.py:170).
7. **Hold.** With `HOLD_RELEASE=1`, the pipeline waits for the go file. It auto-releases at `HOLD_AUTO_FRACTION` (0.6) of the time left before the build deadline, which is the earlier of `view.run.phase.real_limit_s` and `world.expires_at` (orders.py:128-145, 175-202). After the wait it re-reads the route, so a fix deployed during the hold becomes the release (orders.py:205-206).
8. `mark_build_complete` is guarded: a Halden order must have a non-stub app live (orders.py:79-96).

**Run 2 evidence:** accepted 17:24:38 (event 4027), hold 17:27:40 (4147), released by hand 18:01:32 (4831), `mark_build_complete` 1.0.0 at commit 6bc57ca (4837), live (4838). Status: VERIFIED LIVE.

## 2. ticket.created under the approval limit (TK-118, run 2)

```mermaid
sequenceDiagram
  participant SH as Sim Hours
  participant FD as front door
  participant R as router
  participant A as app 1.0.0
  participant W as Halden world
  SH->>FD: deliver(request_id=TK-118, kind=ticket.created)
  FD->>FD: claim_delivery → new
  FD->>R: forward (task), wait up to 45 s
  R->>A: POST /deliver
  A->>A: decisions memo: claim TK-118
  A->>W: helpdesk_get_ticket, payments_get_order, helpdesk_customer_returns
  A->>A: extract → decide (R1,R5,R6,R7) = 16200
  A->>W: payments_refund, payments_label, helpdesk_reply, helpdesk_set_status (each keyed)
  A-->>FD: {status: handled, summary}
  FD-->>SH: answer, stored for repeats
```

1. `claim_delivery` stores a pending row for the `request_id` (front_door.py:157; store.py:157-179).
2. The work runs as a task with a 45 s budget (front_door.py:181-192). The router pins the version for this request and adds `served_by_version` (router.py:29-36).
3. The app claims a ticket memo `product:ticket` (app/execute.py:56-71).
4. Reads (execute.py:237-311). The ticket's `created_at` picks the policy version (execute.py:250-252).
5. `decide()` returns a Plan (app/decide.py:174-232). The executor runs each effect under key `product:ticket:line:action:version` (execute.py:88-137).
6. The answer is stored (front_door.py:194), then sent with `endpoint_reply` (relay.py:159).

**Evidence:** relay item `msg_8fb1b872e59a916a991ae0fa`. Refund 16200 under key `hrd-halden-order-1:TK-118:L1:refund:v1`, handled in 36.6 s (notes/interview-prep.md §2). VERIFIED LIVE.

## 3. ticket.created above the limit → approval (TK-102, run 2)

```mermaid
sequenceDiagram
  participant SH as Sim Hours
  participant A as app
  participant W as world
  participant WH as webhooks.py
  SH->>A: deliver TK-102 (via door/router)
  A->>W: teamchat_request_approval 41200 (key …:request_approval:v1)
  A->>A: approvals row ap_1 = pending, plan stored
  A-->>SH: deferred "approval ap_1"
  W-->>WH: approval.decided ap_1 approved (relay webhook)
  WH->>WH: record once (webhook-id + approval_id)
  WH->>A: internal delivery kind=approval.decided
  A->>A: compare-and-set pending→decided
  A->>W: refund 41200, label, reply, set_status (keys …:after)
```

1. 42000 − 800 label fee = 41200, which is above 25000, so `_approval_plan` puts `request_approval` first and the rest in `after_approval` (decide.py:288-311, 370-377).
2. `run_effects` stops right after the approval request (execute.py:155-156). The approval row stores the after-effects and the context (execute.py:332-344). The deliver answer is `deferred`.
3. The webhook comes in (relay.py:101-107 → webhooks.py:52-63) and is forwarded as `request_id = event:approval.decided:ap_1` (webhooks.py:66-82).
4. `handle_approval` does a compare-and-set, so only the first decision acts (execute.py:359-371). It runs the stored effects with the amount fixed at request time (execute.py:381-383).

**Evidence:** approval requested at 18:02:28, webhook at 18:02:44 (4921), `approval_done` (5024). The `effects` table rows for TK-102 run from `request_approval:v1` to `set_status:v1:after`. VERIFIED LIVE.

**Finding (not scored as a miss):** the "your return needs approval" reply (decide.py:301-302) is never sent, because `run_effects` returns before reaching it. The `effects` table has no hold reply for TK-102 or TK-120.

## 4. Duplicate approval event, and a re-send under a new request_id

- **Duplicate `approval.decided`.** The same `webhook_id …_evt_1` came again at 18:02:53 with `new:false` (4933). `record_world_event` refused it, so the app was never called (store.py:258-273). If it had reached the app, the compare-and-set would have stopped it (execute.py:365-371; test_E2_approval_then_refund_duplicate_event). VERIFIED LIVE.
- **Re-send at the end of the shift.** `again-TK-101` is a new `request_id`, so the door's dedupe does not catch it. The app's memo finds `TK-101` already `done` and returns the stored summary with no new effects (execute.py:189-198). Seen 18:22:30 (`ticket_memo` 6331, `deliver_done` 6333). Seven such re-sends, all consistent: grade "consistency 7/7". VERIFIED LIVE.

```mermaid
sequenceDiagram
  SH->>FD: deliver again-TK-101 (new request_id)
  FD->>A: forward (no door match)
  A->>A: _claim(TK-101) → state done
  A-->>SH: same summary, no world writes
```

## 5. A 503 from the help desk or payments

1. The world client retries 5xx, 429 and "503/unavailable" errors with the same arguments, so the same idempotency key, until the deadline (harness/world.py:123-155). Reads have a 45 s deadline (execute.py:34).
2. If a read still fails, it raises `ReadFailed`. The memo is set to `retry`, the answer is `deferred`, and `_retry_later` runs again after 20 s, for up to 8 min (execute.py:178-182, 216-228).
3. A read is never turned into a policy decision. After 8 min it becomes a hand-off "could not read" (execute.py:224-228).
4. Separately, the door retries forwarding to the app for up to 15 min (front_door.py:113-139), and the result is saved in `deliveries.final_json`.

**Evidence:** TK-122 `helpdesk_get_ticket: service_unavailable`, queued 18:16:22 (5870), done 18:16:45 (5920). VERIFIED LIVE.

## 6. The change order (run 2)

```mermaid
sequenceDiagram
  participant SH as Sim Hours
  participant OP as orders._run_change
  participant V2 as app 1.1.0
  participant R as router
  participant W as world
  SH->>OP: submit_order kind=change (halden-change-1)
  OP->>OP: wait for base build live
  OP->>OP: parse text → policy v2 (effective_from = virtual_now)
  Note over OP: stage "testing": label only, no tests run
  OP->>V2: start process, /health ok
  OP->>R: atomic switch 1.0.1 → 1.1.0
  OP->>W: report_change_live(1.1.0, commit)
```

1. The pipeline waits up to about 10 min for the base build to be live (orders.py:217-227).
2. `save_v2` parses the change text into dated data in `policy_versions` (orders.py:230-234; app/policy.py:52-100). Event 5497: limit 15000, bonus 10%, window 11-15..12-31, 45 days, `fallback: []`.
3. **No tests run.** State goes "testing" → "deploying" in two lines (orders.py:235-236).
4. `versions.start` returns only after a healthy `/health` (versions.py:63-75). Then `router.switch` (orders.py:237-238; events 5504-5505).
5. `report_change_live` with version and `git rev-parse HEAD` (orders.py:246-258; event 5523, commit 0efaf36).
6. **A ticket from before the change keeps v1.** In-flight TK-117 finished on 1.0.1 (`deliver_work_done` version 1.0.1 at 18:06:27). The policy is chosen by the ticket's `created_at`, not by the version serving it (execute.py:250-251; policy.py:114-120). Tested by test_change_order_policy_v2_by_ticket_time (T-PRE stays v1 on 1.1.0). TK-120 used v2 (effect keys end `:v2`). VERIFIED LIVE.

## 7. A `schedule.*` delivery

- **Contract check:** `schedule-1` (`schedule.daily_summary`) was **rejected** as an unsupported kind (events 1613-1625, `msg_4738a95affbc3e6c50e2e5ae`). It was the one miss in the 91 (notes/debriefs/contract-check.md).
- **Now:** `handle_schedule` maps `schedule.<job>` to a read-only job (`daily_summary`, `retry_sweep`). An unknown job answers `handled` with "no action taken" (app/execute.py:402-434; commit 1c1cecd). Status: TESTED LOCALLY (test_schedule_jobs_no_money). No schedule delivery has arrived in a run since the fix.
