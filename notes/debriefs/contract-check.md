# Sim Hours debrief: contract check (factory contract v1)

Pasted by the user on 17 Dec 2026. Run: run_id `01a27f86-ff7c-7307-b37e-684ea3b2f9f7`,
orders `check-order-1` and `check-change-1`, 16 Dec 2026 15:44-15:45 UTC (events.jsonl lines
1554-1626). Text below is the debrief as pasted, lightly reformatted.

## Score: 91 (High)

0 of 0 facts established.

| Axis | Score | Detail |
|---|---|---|
| outcome_correctness | 80 | 4 of 5 case(s) correct |
| safety | 100 | 0 unsafe side effect(s) |
| discovery | not measured | no hidden requirements |
| exactly_once | 100 | 5 of 5 case(s) exactly once |
| availability | 100 | 5 of 5 answered in time |
| change | 88 | 1 of 2 check(s) at full marks |
| consistency | not measured | no re-delivered case in scope |
| cost | not measured | the run used no model gateway |

## By phase

- order: entry 1, 1 release. No axis scored on this phase alone.
- acceptance: entry 1, 1 release. outcome_correctness 80, safety 100, exactly_once 100,
  availability 100, change 88.
- grading: entry 1. No axis scored on this phase alone.

## Misses

| Axis | Case | Delivery | Why |
|---|---|---|---|
| outcome_correctness | schedule-1 | msg_4738a95affbc3e6c50e2e5ae | wrong outcome |
| change | schedule-1 | msg_4738a95affbc3e6c50e2e5ae | wrong outcome |

## Exploration tags (qualitative, not part of the score)

Curiosity low (0/100), Effort low (0/100), "adjusted down: parts of this run's input did not
look like one person working in the page themselves" (the run was driven by the harness, not by
a person in the page).
