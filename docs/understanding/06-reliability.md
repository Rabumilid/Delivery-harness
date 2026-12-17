# 06 · Reliability

## The exactly-once argument, step by step

"Exactly once" here means a world write (money or message) happens once per business action, however many times the request arrives.

1. **Door dedupe.** The first `deliver` for a `request_id` claims a row inside a write transaction (`BEGIN IMMEDIATE`), so two callers can't both win (store.py:157-179). A repeat after the answer gets the stored answer (front_door.py:158-160). Relay items are also deduped by `relay:<message_id>` (relay.py:136-143).
2. **Overlapping duplicates.** If the same `request_id` arrives while the first is still running, the second waits up to 50 s for the first answer. If time runs out it answers `deferred`; it never starts a second run (front_door.py:161-168; config.py:38). Test: test_E1_refund_resent_and_parallel.
3. **Per-ticket decision memo.** A ticket is decided once, whatever `request_id` it arrives under. Later deliveries get the stored summary (execute.py:56-71, 189-198). This covers end-of-shift re-sends under new ids. Live: 7 re-sends, `ticket_memo` events 6331-6373.
4. **Business-keyed effects.** Every world write carries `idempotency_key = product:ticket:line:action:policy[:section]` (execute.py:89-90). An effect already `done` in our table is skipped (execute.py:91-93). If we crash between the world call and our `done` write, the retry sends the same key and the world dedupes it (Sam, sam-idem). Retries reuse the same args (world.py:102-155).
5. **Webhooks.** Deduped by webhook-id, then by event id (webhooks.py:20-31). Approvals then use compare-and-set (execute.py:365-371), so even an event with a new id and a new key acts once.

Live result: run 2 "exactly_once 48 of 48", run 1 "23 of 23" (notes/last_grade.json; events.jsonl line 3391).

## Failure modes

| Failure | What happens | What still holds | Evidence |
|---|---|---|---|
| App process crashes mid-effect | The door's `_work` retries forwarding for 15 min (front_door.py:113-139). The memo row is stale after 150 s and resumes the stored plan (execute.py:68-70, 207-209). Done effects are skipped; a pending one is re-sent with the same key | no double payment if the world honours keys | IMPLEMENTED, UNTESTED. **Nothing restarts a dead app process**: no supervisor |
| Duplicate `deliver` (same request_id) | stored answer replayed | same answer | TESTED LOCALLY (test_E1_refund_resent_and_parallel); 6 `deliver_replay` events |
| Overlapping duplicate | waits for the first answer, else `deferred` | one execution | TESTED LOCALLY (same test, parallel part) |
| Re-send under a new request_id | memo returns the stored summary | no new effects | VERIFIED LIVE: run 2 `again-TK-101` (event 6333); consistency 7/7 |
| Duplicate webhook | `new:false`, app not called | approval acts once | VERIFIED LIVE: ap_1 (event 4933) |
| 503 outage | world client retries ≤45 s per read, then `deferred` and a retry every 20 s for up to 8 min, then hand-off | no decision made on missing data | VERIFIED LIVE: TK-122 (events 5870, 5920); test_503_then_success |
| Slow call near the deadline | 45 s budget → `deferred`; the work finishes in the background and is stored in `final_json` | Sim Hours always gets an answer in time | VERIFIED LIVE: TK-101 deferred at 45.01 s (event 4922); availability 48/48 |
| Relay disconnect | the poller reconnects with backoff ≤30 s; unacked items are re-offered after 30 s with the same message_id and deduped | no item lost or doubled | 90 `relay_poller_error` events, all before run 2 (lines 144-3686), none during it; test_pollers_survive_too_many_polls |
| Front door restart during a run | on start: pending claims dropped (so a retry re-runs them), deferred work resumed, unfinished builds resumed (front_door.py:201-222; store.py:198-205). App processes survive (`start_new_session`). The relay connection drops | memo + keys protect effects | Run 1: restart at 16:23:35 (event 2302) during the build hold; build resumed (`order_resume`). Since then `scripts/run_front_door.sh` refuses to start while `var/run-active.lock` exists (cf20089) |
| Version switch during traffic | `router.forward` pins the route per request; the old process keeps running; in-flight work finishes on the old version | policy chosen by ticket time, not version | VERIFIED LIVE: TK-117 finished on 1.0.1 at 18:06:27 after the switch at 18:06:14 |

### Was the door restart the cause of run 1 ending early?

*Unverified, and the evidence points against it.* The restart (16:23:35) happened during the build hold. The build resumed and went live at 16:42:58 (event 2302 onward). Tickets were then handled from 16:43:20, and `run_ended` arrived at 16:47:21 (event 3381), 9 s after the change order. The run 1 debrief is not saved, so its stated reason is unknown. Paste it and we can settle this.

## What is NOT guaranteed yet

- **No process supervisor.** A crashed app version stays dead until someone redeploys.
- **The relay is unsigned.** We trust whoever holds the relay key.
- **Exactly-once depends on the world honouring `idempotency_key`.** We have Sam's word and the grade, but no test against the real world.
- **The memo blocks a second decision forever.** If the first decision was wrong (TK-131), a re-send cannot correct it. That is by design.
- **Webhook forwarding gives up** after 29 attempts (about 6 min) and logs `webhook_to_app_failed` (webhooks.py:70-82). Nothing retries it later.
- **One SQLite file, one machine.** No backup during a run. `var/` is gitignored.
- **Background results aren't pushed to Sim Hours.** A `deferred` answer's final outcome is only in `deliveries.final_json`. We never send an inbound progress webhook.
- **Tests leak into the real log.** tests/test_worldapi_real_names.py and test_model_extract.py write to events.jsonl (e.g. lines 1654, 1765, 6967-6970).
