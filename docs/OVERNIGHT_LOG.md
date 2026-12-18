# Overnight log (2026-12-18 → 19)

<!-- MORNING REPORT goes here at the end -->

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
