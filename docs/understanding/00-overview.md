# 00 · Overview

Read this first. Each later file goes deeper on one part; links are at the bottom.

**Status labels used in every file**

| Label | Meaning |
|---|---|
| VERIFIED LIVE | Seen working in a Sim Hours run. The run and the delivery id are given. |
| TESTED LOCALLY | A test passes, or the fake-world replay shows it. |
| IMPLEMENTED, UNTESTED | The code exists, but no test or run shows it working. |
| PLANNED, NOT BUILT | It does not exist yet. |

A claim with no citation is marked *unverified*.

## The client problem in 5 lines

1. Halden Trail sells outdoor gear and gets about 400 return and refund requests a week (conversations/runs/run1-halden-order-1.jsonl, rosa-4).
2. Rosa (head of customer operations) wants routine tickets closed without her team, and zero refunds that break the policy. Her target is at least 70% closed without a person (mold/halden-trail.yaml:63, from rosa-1).
3. Every decision must follow a 12-rule returns policy (R1-R12) and cite it (notes/policy/returns.md).
4. A general agent could invent amounts or follow instructions hidden in a customer's message. Refunds are irreversible (notes/factory_contract_v1.md:39).
5. So we built a dedicated app: code computes the money, customer text is only data, and anything unclear goes to a person (README.md "Design rules").

## What the harness is

**The build half.** Sim Hours sends an order through `submit_order`. The harness takes a read-only snapshot of the client's world, interviews the client's people (`ask_person`), reads the policy pages, starts version 1.0.0 of the app as its own process, routes traffic to it, and calls `mark_build_complete` (harness/orders.py:148-212). **The harness does not write the app.** Its "building" and "testing" stages only change the order's status label (harness/orders.py:166-167). The app in `app/` was written by Claude Code while you steered it. All 29 commits carry a `Co-Authored-By: Claude Opus 5.5` trailer (`git log`). See [11-status-and-friday-gaps.md](11-status-and-friday-gaps.md).

**The run half.** During the shift, Sim Hours calls `deliver` once per ticket and sends webhooks for approvals and settlements. The front door removes duplicates, then the router forwards the work to the live app version. The app reads the ticket and the order, decides with a pure function, and acts on the world with keyed, retry-safe calls (harness/front_door.py:147-198, app/execute.py:184-234). A change order mid-shift starts a new app version and switches traffic to it, without restarting the front door (harness/orders.py:215-259).

## Component diagram (as it exists today)

```mermaid
flowchart LR
  SH[Sim Hours] -- relay: inbox_next / reply --> RP[3 relay pollers<br/>harness/relay.py]
  SH -. HTTPS /mcp, signed<br/>(built, not used in runs) .-> AUTH[AuthAndLog<br/>front_door.py:321]
  RP --> FD[Front door tools<br/>describe · submit_order · order_status · deliver]
  AUTH --> FD
  FD --> DB[(SQLite var/harness.db<br/>11 tables)]
  FD --> OP[Order pipeline<br/>orders.py]
  OP --> DISC[Discovery<br/>discovery.py]
  OP --> VM[Version manager<br/>versions.py]
  OP --> RT[Router<br/>router.py]
  FD -- deliver --> RT
  RP -- webhook items --> WH[Webhooks<br/>webhooks.py] --> RT
  RT -- POST /deliver --> APP1[app 1.0.x :8710+]
  RT -- POST /deliver --> APP2[app 1.1.x :8712+]
  VM -. starts .-> APP1 & APP2
  APP2 --> EX[extract → decide → execute<br/>app/]
  EX --> WORLD[Halden world MCP<br/>helpdesk · payments · teamchat]
  DISC --> WORLD
  OP -- mark_build_complete<br/>report_change_live --> WORLD
  EX --> DB
  FD & EX --> LOG[[events.jsonl]]
  MOLD[mold/halden-trail.yaml] --> EX
```

## Scores so far

| Run | Score | No-app baseline | Source |
|---|---|---|---|
| Contract check (run_id `01a27f86…`) | **91** (high) | not given in the debrief | notes/debriefs/contract-check.md |
| Halden Trail run 1 (`01a27f9e…`) | **77** (above average) | 46, *unverified*: it comes from your message about run 1 and is in no file | events.jsonl line 3391 (grade inside a `run_ended` error) |
| Halden Trail run 2 (`01a27fe2…`) | **93** (high) | *unverified*, no figure saved | notes/last_grade.json |

The run 1 and run 2 debriefs are not saved in the repo. Per-delivery misses for run 2 come from notes/interview-prep.md, which was transcribed from a debrief you pasted earlier. See [10-runs-and-learnings.md](10-runs-and-learnings.md).

## Files in this pack

[01 architecture](01-architecture.md) · [02 request lifecycles](02-request-lifecycles.md) · [03 data model](03-data-model.md) · [04 decision core](04-decision-core.md) · [05 contract and protocol](05-contract-and-protocol.md) · [06 reliability](06-reliability.md) · [07 discovery and mold](07-discovery-and-mold.md) · [08 testing](08-testing-and-verification.md) · [09 design decisions](09-design-decisions.md) · [10 runs](10-runs-and-learnings.md) · [11 status and Friday gaps](11-status-and-friday-gaps.md) · [12 glossary](12-glossary.md)
