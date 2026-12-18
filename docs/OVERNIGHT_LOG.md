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
