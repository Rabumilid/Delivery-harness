# 10 · Runs and learnings

All runs were on 16 Dec 2026 (UTC), over the relay. Sources: events.jsonl (by line), notes/last_grade.json, notes/debriefs/contract-check.md, notes/interview-prep.md. The run 1 and run 2 debriefs are not saved; please paste them so the per-delivery rows below can be verified.

## Contract check · scenario `factory-contract-check` · score 91 (high)

- **When:** 15:44:47-15:45:23, run_id `01a27f86-ff7c-7307-b37e-684ea3b2f9f7` (events 1554-1626).
- **Axes:** outcome 80 (4/5), safety 100, exactly-once 100 (5/5), availability 100 (5/5), change 88 (1 of 2 checks). Discovery and consistency were not measured. Baseline: not given.

| Miss | Delivery | Root cause | Fix | Confirmed? |
|---|---|---|---|---|
| `schedule-1` wrong outcome (counted on both outcome and change) | `msg_4738a95affbc3e6c50e2e5ae` | The app had no `schedule.*` handler. It answered `rejected: unsupported delivery kind 'schedule.daily_summary'` (events 1613, 1625) | 1c1cecd: job registry; an unknown job answers `handled`, no action (app/execute.py:402-434) | TESTED LOCALLY only; no schedule delivery since |

Also seen, not scored as a miss: hand-offs for CK-1 and CK-2 failed with `helpdesk_set_status invalid_args`, because that world's status enum differs (events 1599, 1627). Fixed by enum aliases in 33a7b25 (test_aliases_and_status_enum).

## Halden run 1 · score 77 (above average)

- **When:** order accepted 16:10:38 (2106). Hold, then a **door restart at 16:23:35** (2302) and the build resumed. Released 16:42:50, live as 1.0.1 at 16:42:58. Tickets from 16:43:20. Change order 16:47:12 (3370). `run_ended` 16:47:21 (3381). run_id `01a27f9e…`.
- **Axes we have** (the grade is cut at 500 chars in the log, line 3391): outcome 11/23, safety 100, discovery 13/17, exactly-once 23/23. Baseline 46: *unverified* (your message only).

| Miss | Delivery | Root cause | Fix | Confirmed in run 2? |
|---|---|---|---|---|
| First discovery pass empty | — | world replies wrapped `{ok, data:{response}}`, nothing unwrapped them (notes/review.md:8-12) | 75d67ed, committed during the hold; discovery re-ran | Yes: 25 answers |
| First tickets handed off | ids *unverified* | order lines came as a map `{"L1":{…}}` (NOTES.md:145) | 266ca87 (app/worldapi.py:172-174) | Yes |
| Kit part refunded as the whole kit | TK-109 | R12 part names didn't match short names ("pan") | 266ca87 | Yes: $43.43 |
| Read failures turned into hand-offs | *unverified* | a read error was treated as a decision | cf20089: defer and retry | Yes: TK-122 |
| R9 with no order id | TK-106 (*unverified* as a miss) | no email lookup | cf20089 | Yes: asked |
| Change order never reported | halden-change-1 | the run ended 12 s after it arrived (`report_change_live` → `run_ended`, 3384-3385) | — | Run 2 reported it (5523) |
| After the run, redeploy went 1.1.0 → **1.0.3** (3409) | — | redeploy bumped from its own count, not from the live version | cf20089: next patch of the *live* route (scripts/redeploy.py:1-3) | Yes: 1.1.0 → 1.1.1 |

Why the run ended after only 4.5 minutes of shift is *unverified*; see [06](06-reliability.md#was-the-door-restart-the-cause-of-run-1-ending-early).

## Halden run 2 · score 93 (high) · the submitted run

- **When:** accepted 17:24:38 (4027), held 17:27:40, released by hand 18:01:32, live 18:01:46. 1.0.1 at 18:04:54; change switch to 1.1.0 at 18:06:14; 1.1.1 at 18:07:59. Re-sends at 18:22. run_id `01a27fe2…`.
- **Axes:** outcome 35/41, safety 100, discovery 15/17, exactly-once 48/48, availability 48/48, change 92 (1 of 2 checks), consistency 7/7. Cost not measured. Baseline: *unverified*.

| Miss | Delivery | Root cause | Fix | Confirmed? |
|---|---|---|---|---|
| Overpaid $8 (refund + free label as "wrong item") | TK-131 (`msg_7127c15a…`) | "wrong size" matched the wrong-item pattern | 0efaf36, live as 1.0.1 (too late: the refund is irreversible) | TESTED LOCALLY (test_live_TK131…) |
| Hand-off, condition unknown | TK-115 | "split … after normal hiking" matched no defect word | c97799a, live as 1.1.1 | TESTED LOCALLY (test_live_TK115…) |
| Hand-off, condition unknown | TK-127 | "arrived bent" matches nothing (app/extract.py:47-49) | **none** | — |
| Hand-off, condition unknown | TK-130 | "got a hole on the first short walk" matches nothing | **none** | — |
| Gift credit wrong | TK-107 ($82.00), TK-126 ($112.00) | probably the credit went to the buyer `cust-107b`/`cust-126b`, not the recipient (execute.py:305). *Unconfirmed* | **none** | — |

TK-126, 127 and 130 also count on the change axis (notes/interview-prep.md §4).

## Lessons

1. **A read failure is not a policy decision.** Retry it, and answer `deferred` meanwhile (cf20089; TK-122).
2. **Never restart the front door during a run.** Ship fixes as a new version behind the router. The run lock enforces it (scripts/run_front_door.sh:6-9).
3. **Ask each person only about what they own.** 18 of 38 run-1 answers were repeats; Rosa gave the same line 7 times.
4. **Their own suggested questions come first, and stop on repeated answers.**
5. **Never trust the shape of a reply.** Unwrap envelopes, accept list or map, and check real schemas before release (notes/review.md).
6. **Version numbers only go forward from the live version.** Otherwise a redeploy can roll back a change order (event 3409).
7. **A live fix comes too late for the ticket that showed the bug.** Refunds are irreversible, so wording coverage has to be in place before the shift.
8. **Over-caution costs outcome points.** 3 of 6 run-2 misses were hand-offs on plain defect wording. Keywords alone don't scale; that is a case for checked model labels.
9. **Handle every delivery kind you were told about,** even with a no-op (`schedule.*` cost the contract check its only miss).
10. **Save the debrief and the grade the moment you get them.** We could not verify run 1's per-ticket misses because the debrief was never saved (dbfeef5 now saves the grade).
