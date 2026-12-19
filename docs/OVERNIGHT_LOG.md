# Overnight log (2026-12-18 → 19)

## MORNING REPORT (written 05:08 UTC, 2026-12-19)

**RUN-READY at 05:08 UTC, code at commit 794c850** (tag `run-ready-1` = this log commit, same code; A7 is PARTIAL, see below).
Nothing is pushed: this machine has no credentials for origin. Push first: `git push origin main --tags`.

### Task status
| task | status | evidence |
|---|---|---|
| A1 sectioned mold writer | done | 71cfa88 + many shape fixes (rehearsals 3–15) |
| A2 examiner rows, one rule per call | done | 58a5c4c; rehearsal 13: 12/12 rules got rows |
| A3 generic box-desk capabilities | done | 3707485 |
| A4 contract orders → minimal app | done | 3ddd47c, tests/test_contract_local.py |
| A5 build↔gate loop + release policy | done | tests/test_orchestrator.py |
| A6 full suite | done | fast 314 (at 794c850) + slow 34 (at 04:42) passed |
| A7 box-desk end-to-end | **PARTIAL** | every stage runs; no generated version has passed the gate yet (best: rehearsal 15, functional 0.737 vs bar 0.8, safety failed on one rule). Each run released the kernel safe pack: 0 duplicate effects, every delivery answered in ≤ 0.01 s, change order live by blue-green every time |
| A8 preflight READY + tag | done | `scripts/preflight.py` → READY (04:43) with FACTORY_MODE=1 HOLD_RELEASE=1 RUN_BUDGET_USD=0.80 |
| B1 mutation testing + change classifier | done | ff8658f, 7e5fcb4 |
| B2 evidence generators | done | 579a5f6 (`scripts/evidence.py`, deterministic: tests/test_evidence.py) |
| B3 Halden rebuild into a bot repo | **not done** | costs money and creates public bot repos; command below, run it when you want it |
| B4 re-run + tag run-ready-2 | not done | waits for A7/B3 |
| C1 Dockerfile | done (partial check) | image builds; inside it with `--network none`: fast 309 passed + scripted end-to-end pipeline tests. NOT done: a real-model rehearsal inside the container with a fake gateway process |
| C2 DESIGN / README / CLAIMS drafts | done (DRAFT) | docs/drafts/ |
| C3 final-candidate | not done | |

### Rehearsal results (box-desk world, real models; product = new product, CO = change order)
| # | molding | checks (model + derived) | gate rounds | best functional | outcome | change live | dup effects | spend |
|---|---|---|---|---|---|---|---|---|
| 8 | ok (rules fell back) | 2 + 4 | 3 | 0.0 | safe pack | 93 s | 0 | $0.020 |
| 11 | product failed; CO ok | 18 + 8 (CO) | 3 | 0.22 (replay after fixes 17/26) | safe pack | 16 s | 0 | $0.028 |
| 13 | ok first time | 22 + 8 | 3 | 0.214 (replay after fixes 21/34) | safe pack | 147 s | 0 | $0.014 |
| 14 | product failed ($literal:); CO ok | CO checks | 3 | 0.0 (replay after fixes 12/24) | safe pack | 472 s | 0 | $0.014 |
| 15 | ok first time | 17 + 12 | 3 | **0.737** | safe pack | 262 s | 0 | $0.010 |
| 16 | product failed (reason code unbound); CO ok | CO checks 19 | 3 | 0.0 (replay after kernel fix 7/19) | safe pack | 162 s | 0 | $0.011 |
| 17 | product failed (cap path given as a key, overwritten by rules; fixed 794c850, offline clean); CO ok | CO 32 | 3 | 0.0 (replay 4/32: NOT diagnosed: no facts extracted, every case fell to the safe default) | safe pack | 428 s | 0 | $0.023 |
Availability in every shift: 19/19 deliveries answered, max latency 0.01 s, 0 over budget, 0 kernel errors.
Full per-run detail: the Entries table below.

### Spend
Tonight on OpenRouter: about **$0.235** (key remaining $2.8456 at 20:33 → $2.6107 at 05:05; $0.235 spent), under the $0.60 cap and
above the $2.50 floor. Remaining for Saturday: $2.6107 of the $3.00 key (reserve $0.50 never spent).

### What you must do in the morning
1. `git push origin main --tags`
2. Start the run (terminal 1):
   `export FACTORY_MODE=1 HOLD_RELEASE=1 RUN_BUDGET_USD=0.80; .venv/bin/python scripts/preflight.py && ./scripts/run_front_door.sh`
   Watch: `.venv/bin/python scripts/watch.py 15` (terminal 2). Release a held version: `./scripts/release.sh`.
   After the run: `rm var/run-active.lock`.
3. Expect a **safe-pack release** (hand-off only) unless the gate passes; the generated product is
   close but not yet green. During HOLD_RELEASE read the review notes and decide.
4. Container for the Sim Hours registry (don't run until you have the registry name):
   `docker build --platform linux/amd64 -t <registry>/delivery-factory:<tag> .` then
   `docker push <registry>/delivery-factory:<tag>`.
5. Your decisions: (a) run B3 (Halden rebuild, public bot repos + ~$0.02):
   `.venv/bin/python scripts/rehearse.py --github --product halden-trail-factory --budget 0.15`;
   (b) mark your own parts in docs/drafts/README.md "Credits"; (c) whether to raise the gate's
   functional bar or keep 0.8; (d) open factory gap seen in rehearsal 16: the mold writer left a
   required free-text argument (a credit's reason code) unbound through every repair. Proposed fix
   (not built): as a last resort, fill an unbound free-text descriptive argument (reason/code/note)
   with the effect's name, marked as a default in the review notes. Say if you want it (D79).
   (e) rehearsal 17's change order: no facts were extracted for any case (open, not diagnosed);
   start there next: `PYTHONPATH=. .venv/bin/python <scratch>/one.py rehearsal-20261219-045606 s-1-r1`.


## Rules in force
- No Sim Hours run, no front-door restart while var/run-active.lock exists.
- OpenRouter: tonight hard cap $0.60 AND stop paid calls when the key's remaining credit < $2.50
  (check: `.venv/bin/python scripts/or_credit.py` → exit 2 = stop paid). Per rehearsal RUN_BUDGET_USD=0.15.
- Start: remaining $2.8456 (used $0.1544 of $3.00) at 20:33 UTC → paid headroom tonight ≈ $0.35.

## Entries
| time (UTC) | task | result | tests | commit | OpenRouter remaining |
|---|---|---|---|---|---|
| 20:33 | start | state: main @ 30fd45c, no run lock | — | 30fd45c | $2.8456 |
| 20:38 | A1 sectioned mold writer | done. Reproduced the contract-check failure from events (synthetic 0-tool world started a factory build → "mold has no rules"); fixed for real by A4 routing (below). Mold now written as frame + rules/calcs sections, each validated + one repair, bad rules → marked default hand-off, bad jobs dropped (D73) | fast 258 passed | 71cfa88 | $2.8456 |
| 20:39 | note | `git push` fails: origin has no credentials on this machine (not the bot's repo; I won't use the bot token for it). Commits stay local; push in the morning: `git push origin main --tags` | — | — | — |
| 20:39 | A4 contract orders | already done in 3ddd47c (synthetic world → minimal app, never the factory; test_contract_local) | 5 passed | 3ddd47c | — |
| 20:55 | A2 examiner rows | done. One rule per call, compact rows, compiled by the gate; derived boundary + duplicate/re-send/injection/read-503 checks; Groq JSON mode off (fixes HTTP 400 "Failed to generate JSON": live try 4/4 rules → 3 rows each, ~2 s); NVIDIA disabled (410); or-qwen3.7-flash fallback (live try 5/5 calls answered, 4 usable). D74 | fast 266 passed; examiner_rows 8 | 58a5c4c | $2.8456 |
| 21:00 | A3 generic capabilities | done. Mold timezone (from profile), weekday/local_time/local_date/hours_between/cutoff/now operands, days in client zone, per-type params {param,key}, jobs in client day, JobView.items/count_by/sum_by, topics from "Responsible for" text. Already present: non-money writes with idempotency+memo, multi-system gather, safety facts block money + irreversible effects. D75 | fast 274 | 3707485 | $2.8456 |
| 21:00 | A5 build↔gate loop | verified (no change): failing rule ids only → builder (builder.py:344), N=3, verdict = safety 100% + functional ≥ 0.8, fallback best safe version / safe pack with reason (tests test_orchestrator: gate_failure_rebuilds_with_feedback, never_green, out_of_time, budget_stop) | — | — | — |
| 21:06 | A6 full suite | green | 308 passed (fast + slow), 6m41s | 3707485 | — |
| 21:15 | A7 box-desk rehearsal 1 | invented box-subscription world (tests/fixtures/worlds/boxdesk, profile via the real profiler) + shift runner (dup, re-send, 503 window, approvals, job, change order switch). Found: classifier did not know pause/skip/swap or `approvals_request`; mold frame `time: {now: true}`; safe pack's unbound status stopped every hand-off; change order without a mold fell back. All fixed (b5ae50c, ce5aad7) | fast 278 | b5ae50c | $2.8452 |
| 21:40 | A7 box-desk rehearsal 2 | whole pipeline ran (33 questions, 31 examiner rows on 16 rules, 3 gate rounds, change order built) but gate 0/25: the mold had no intent fact (every acting rule fired for any request), record values as keyword-less facts, schedule and approval events as delivery kinds, money action as object, question ids as cites, `snap.` gather args unresolved. Fixed in the factory (critic + deterministic conversions + guidance), not in the product. Spend $0.040 | fast 278 | 2b460e3 | $2.8433 |
| 21:58 | A7 box-desk rehearsal 3 | mold had intent fact + paths, but gate 5/40 → safe pack. Offline replay found kernel gaps: `snap.`-prefixed kind paths and `[n]` indexes unread (intent never extracted), empty `when` raised; model bind sources like `$param.pause_weeks` unreadable; approvals.effect named the money tool; credit written as a plain effect. Fixed generically; replay of the same checks against the same pack 5/40 → 18/40 before the bind/approval fixes. Change order fell back (unbindable args: same bind fix). Shift: 7/17 outcomes (safe pack), 0 duplicates, max latency 0.01 s, change live 71 s. Spend $0.035 | fast 283 | ccdfcb9 | $2.7682 |
| 22:08 | A7 box-desk rehearsal 4 | molding frame failed (job post channel unbound; a manifest value not a string) → safe pack. No raw answer kept, so fixed generically: object-shaped bind/cap values accepted, schema-pinned args bound, rules for jobs/kernel webhooks dropped, raw mold answers now kept. Shift 7/17 (safe pack), 0 duplicates, change live 17 s. Spend $0.011 | fast 285 | 2076e4a | $2.7569 |
| 22:20 | A7 box-desk rehearsal 5 | frame failed again (sign_off: false; `$lit.4`; channel bound to a parameter). Raw answers kept this time: all 4 saved frames pass offline after the fixes. Shift 7/17 (safe pack), 0 duplicates. Spend $0.003 | fast 286 | 5efdd43 | $2.7538 |
| 22:40 | A7 box-desk rehearsal 6 + B1 | frame failed (bool fact values; flat dotted bind keys; bind under tool names; approval subject seen as an id). Fixed generically; all 16 saved frames from rehearsals 3–6 pass offline. B1 mutation testing added to the gate (passing versions; record gate/mutations-<v>.json). Spend $0.003 | fast 289 | ff8658f | $2.7507 |
| 22:50 | A7 box-desk rehearsal 7 | frame failed on args the rules would pass (reason_code, sku_in) + change order decision_event spelling (approval_decided vs approval.decided). Fixed (not yet run: user runs tests from here). Spend $0.003 | not run | 5b45710 | $2.7475 |
| 03:45 | A7 box-desk rehearsal 8 (run by user) | first run where molding passed, then examining → 3 builds → 3 gates. But the rules section fell back to default hand-off rules: answer 1 had calc inputs as objects, the repair dropped every rule source. Change order inherited the default mold, repeated it, and did not restate bindings. Fixed; offline both saved rules-2 and change-1 answers are now clean. Tests: fast 291 passed (user). Spend $0.020 | fast 291 (before fix) | fa9f555 | $2.7475 → ~$2.727 |
| 03:55 | A7 box-desk rehearsal 9 (run by user) | molding failed: after the rules, credits_issue reason_code, chat_post channel and the credit cap were still unbound; the critic asked for bind/caps but the rules answer could not carry them, so repairs could not fix it. Fixed (rules section may add bind/caps; unbound list sent up front). Not yet run. Spend $0.007 | — | f41abc1 | ~$2.72 |
| 03:58 | A7 rehearsal 10 (user) | molding: rules gave bind as {lit: …} and nested caps; accepted now; offline frame-1+rules-1 clean. Spend $0.006 | fast 296 | 667019a | $2.7146 |
| 04:05 | A7 rehearsal 11 + B1/B2/C1 | new product: frame cap as {line, amount} object → fixed (38ea62b). Change order: FIRST real mold through molding → examiner 26 checks (18 model rows + derived) → 3 build/gate rounds, gate 0.22 → safe pack. Replay after kernel fixes (cutoff operands, digit→int, enum 'other' default, flat keys, rule args win) 4/26 → 17/26. B1 change classifier done (7e5fcb4); B2 evidence generator done, deterministic (579a5f6); C1 Dockerfile builds (2b33f19). Spend $0.028 | fast 305 | 2b33f19 | $2.6869 |
| 04:14 | A7 rehearsal 12 | frame failed on role names/inline effects in hand-off and replies, approvals "", comma roles, undeclared world webhook → all fixed, all saved frames of rehearsals 3–12 pass offline. Spend $0.004 | fast 306 | b0c17fa | $2.6830 |
| 04:28 | A7 rehearsal 13 | FIRST new product through molding first time: 22 examiner rows (12/12 rules) + 8 derived, 3 build/gate rounds, gate 0.214 -> safe pack. Cause: rule args written as "$snap.x" strings were literals (id guard refused) and fact bindings in the manifest. Fixed; offline replay 5 -> 21/34. Remaining misses are examiner mistakes (after-cutoff times still before the cutoff), a world gap (no SKU in a swap payload: kernel refuses, correct) and a calc returning no lines. Shift: 0 duplicates, max 0.01 s, change live 147 s. Spend $0.014 | fast 308 | f3573e4 | $2.6691 |
| 04:39 | A7 rehearsal 14 | new product: frame bound reason_code as "$literal:x" (colon) → unbound → safe pack (fixed 2a49fa9; offline clean). Change order built fresh (17 rules, examiner wrote checks, 3 build/gate rounds) but gate 0: ticket.created listed 3× (once per entity), the last had an entity key unreadable before gather → every delivery rejected. Fixed; offline replay 0 → 12/24; remaining misses are examiner fixtures (basic cancel kept a founding customer from sample data) and pause-weeks expectations. Shift: 0 duplicates, max 0.01 s, change live 472 s. Spend $0.014 | fast 310 | bea4e61 | — |
| 04:49 | A7 rehearsal 15 | best so far: molding first time, 17 model rows + derived (29 checks), 3 build/gate rounds, functional 0.737 (bar 0.8), safety failed on 1 rule (dup/re-send of the before-cutoff skip). Causes: days_between written [ship_date, now] (sign reversed: spec never said the direction); intent keyword 'missing item' missed reordered text; examiner kept sample values that let an earlier rule decide. All three fixed (915ec54). Change order → safe pack. Shift: 0 duplicates, max 0.01 s, change live 262 s. Spend $0.010 | fast 311, slow 34 | 915ec54 | $2.6456 |
| 04:56 | A7 rehearsal 16 | product: credit reason_code never bound through 3 mold tries → safe pack (open gap, see report). Change order: gather args written "$payload.id" were literals → every read skipped → gate 0. Kernel fix 422f914; replay 0 → 7/19. Shift: 0 duplicates, max 0.01 s, change live 162 s. Spend $0.011 | fast 312 | 422f914 | $2.6380 |
| 05:05 | A7 rehearsal 17 | product: cap given as {path-as-key} then overwritten by rules caps without a path → safe pack (fixed 794c850; offline clean). Change order: 32 checks, 3 rounds, gate 0: no facts extracted at all (open, not diagnosed). Shift: 0 duplicates, max 0.01 s, change live 428 s. Spend $0.023 | fast 314 | 794c850 | $2.6107 |
| 05:11 | rehearsal 17 follow-up | no-facts cause: kind text/time paths written "$snap.ticket.text" were unread by get_path → no text reached extraction. Kernel fix + gate duplicate check now compares with one delivery (a rule wrote two notes in one plan; the old check called that a duplicate). Replay 4 → 25/32, safety all pass. Testing floor lowered to $2.00 (owner) | fast 316 | bf3320a | $2.6105 |
| 05:15 | rehearsal 18 stopped | stopped by me after molding + examining (new product molded first time; 10 GLM rows + 8 derived on 6/6 rules) because the owner is starting the real Sim Hours run; no result | — | bf3320a | $2.61 |
| 05:27 | rehearsal 19 | product molded first time; examiner (qwen fallback, Groq not answering) 11 rows on 7/7 rules + 8 derived; gate 0.333 x3 → safe pack. Cause 1: money calc returned a bare int (kernel wanted lines) → every credit handed off; kernel now accepts one amount. Cause 2 (open, D79): credit reason_code bound to a non-existent source → guard refuses, correctly. Shift: 0 duplicates, max 0.01 s, change live 72 s. Spend $0.018 | fast 318 | 7c9046a | — |
| 05:34–06:26 | LIVE practice run larkspur-order-1 (run 01a28cc7…) | Old code: the view envelope had an extra 'scoring' field, so the profile was empty (0 personas, 0 kinds), discovery asked 0 questions, the mold came from the order text only; gate failed 3×, giving the kernel safe pack, then review hold. The front door stopped at 06:26:11 (clean shutdown) after the manual release | — | — | — |
| 06:27 | live fix 1 | envelope unwrap tolerates extra fields (view.py + world.py); front door restarted FORCE=1 (user: "run everything by yourself") | fast 318 passed | c7070f1 | — |
| 06:33 | live fix 2 | mark_build_complete rejected commit_sha 'unknown': the fallback release now commits release/<version>/ to the bot repo and pushes. Accepted: commit 33db57b, repo rabumaharness/hrd-larkspur-order-1; order live v1.0.0 (safe pack) | fast 319 passed | 245cafb | — |
| 06:40 | live shift | 56+ deliveries on this front door (125+ total), all handled in ≈1 s, no kernel errors, all world calls ok; unit test for the release commit added | fast 320 passed | b6f7aba | — |
| 06:49–07:08 | LIVE relay hang | all 3 relay pollers stopped at 06:49:58 (process alive, sockets CLOSE-WAIT) right after a burst of Sim Hours timeouts (06:48, also one app write timeout, LR-44 deferred); no poll for 17 min, ≈ LR-54..LR-140 unanswered. Front door restarted 07:08 (same code); backlog answered in seconds | — | — | — |
| 07:15 | relay watchdog | a poller with no progress for WAIT_S+75 s is replaced (cancelled, not awaited; the old one exits if it wakes). Test with a poller deaf to cancellation | fast 321 | 8ef4302 | — |
| 07:32 | LIVE run 1 ended | 211 deliveries answered (209 handled, 1 deferred LR-44 write timeout, 1 rejected: schedule.packing_report unknown to the safe pack); latency median 1.4 s, max 30.6 s; 2 replies past deadline (≤2.3 s, both at the relay hiccups); 0 kernel errors. Everything handed to a person (safe pack): no money, no approvals. Scoring per view: best of 6 graded runs (pass@6) | — | — | $2.5657 |
| 07:35 | D79 merged + full suite | D79 (built on a branch during the run) merged after the run ended; run lock removed; my front door stopped | full 356 passed | f21f996 | $2.5657 |
| 07:55 | run 1 grade | 44 (no-app baseline 46; best of 6 counts): outcome 4/42 (safe pack), discovery 0/7 (empty profile), availability 208/312 (relay hang 06:49–07:08 + Sim Hours timeouts 06:48), change 0/2 (change order arrived during the hang, never reached us), consistency 9/12 (same cause), safety 100, exactly-once 100 | — | — | $2.5657 |
| 08:05 | rehearsal 20 + fixes | product gate 0/24: kind without entity_key → every delivery rejected; hand-off dropped the rule's own note/reply; gate delivered T-<scenario> ids so id-specific checks always failed. Fixed (factory + kernel + gate); replay 0 → 16/24 | full 360 | aa1a150 | $2.5383 |
| 08:15 | rehearsal 21 + fixes | one unbindable swap effect failed the whole mold → safe pack. Now only its rules become marked hand-offs; saved answers replay clean. Also 'Irish time' etc. → IANA zone, full tool descriptions to the mold writer | fast 327 | 64e5482 | $2.5383 |
| 08:25 | rehearsal 22 | product released a GENERATED pack (functional 0.62, safety ok): expected outcomes 12/17 (best so far, was 7/17); change order still fell to the safe pack | — | — | $2.5169 |
| 08:30 | D80/D81 (owner) | fallback = best generated version whose kernel guards held (kernel_ok), then best all-safety, then safe pack; run 2 with HOLD_RELEASE=0 | fast 330 | 1ddc098 | $2.5169 |
| 08:35 | discovery hints | fulfilment roles → cutoffs/safety/reports; account-manager/business roles → customer_types/limits (before finance) | 26 | 2db9165 | $2.5169 |
| 08:45 | rehearsal 23 + fixes | D80 released a kernel-safe 12% version that rejected every delivery (entity_key payload.ticket.id). Fixed: nested keys normalised, kernel convention fallback, and a generated fallback must beat the safe pack's score on the same checks | fast 331 | a1be556 | $2.5169 |
| 08:55 | rehearsal 24 + fixes | product 8% (bar worked: safe pack); cause: mold's own entity key/gather/binding paths (payload.id, $id) unreadable. Kernel now fills the mold's entity key in a payload copy; brief's payload fields go to the mold writer; payload text/time read from the record. Replay 6 → 20/35 | fast 333 | 487764c | $2.4523 |
| 09:00 | rehearsal 25 | generated versions released for product (56%) and change order (51%); expected outcomes 10/17, 0 duplicates, $0.009. Unknown action shape {calc,key} now caught by the validator | fast 334 | 666b0eb | $2.4523 |
| 09:02 | run 2 ready | preflight READY (FACTORY_MODE=1 HOLD_RELEASE=0 RUN_BUDGET_USD=0.80); front door started (pid 883338); Sim Hours relay answering 502 Bad Gateway, pollers retrying | — | 666b0eb | $2.4523 |
