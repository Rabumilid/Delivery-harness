# 12 · Glossary

One line per term, and where it lives in the code. "None" means the concept is not built.

| Term | Meaning | Where |
|---|---|---|
| **Sim Hours** | The simulator that sends orders, tickets and webhooks and grades the run | external |
| **Factory contract v1** | The 4 tools a factory must serve: describe, submit_order, order_status, deliver | harness/front_door.py:42-198; notes/factory_contract_v1.md |
| **Harness** | Our factory: front door, pipeline, router, versions; it hosts products | harness/ |
| **Product app** | The thing built for a client; here the Halden refund desk | app/ |
| **Front door** | The MCP server Sim Hours talks to | harness/front_door.py |
| **MCP** | Model Context Protocol: JSON-RPC tools over HTTP | `mcp` SDK |
| **Stateless transport** | MCP 2026-07-28 Streamable HTTP with no session; each POST is complete | front_door.py:525-531 |
| **SSE** | Server-sent events: a streamed reply with keep-alive pings | `RESPONSE_MODE`, config.py:30 |
| **Relay** | Sim Hours' inbox we poll outbound instead of exposing a URL | harness/relay.py |
| **Poller** | One of 3 loops calling `endpoint_inbox_next` | relay.py:170-203 |
| **Standard Webhooks** | Signature scheme: `webhook-id`, `webhook-timestamp`, `webhook-signature v1,<b64 HMAC>` | front_door.py:250-260 |
| **whsec_ secret** | The signing secret; the base64 key follows the prefix | config.py:52-60 |
| **Freshness window** | Max clock skew for a signature: 5 min | config.py:34 |
| **Order** | A `submit_order` call: `new_product` or `change` | `orders` table |
| **Change order** | A mid-shift request to change the live product | harness/orders.py:215-259 |
| **Delivery** | One `deliver` call: a ticket, a schedule tick, or an internal webhook event | `deliveries` table |
| **request_id** | Sim Hours' id for a delivery; re-sends get new ones | front_door.py:157 |
| **Deferred** | "Accepted, still working": answered within the budget, finished in the background | front_door.py:142-145, 188-192 |
| **Deliver budget** | 45 s to answer `deliver` (the contract allows 60) | config.py:37 |
| **Idempotency key** | A string that makes a repeated write a no-op; ours is built from business identity | app/execute.py:89 |
| **Business identity** | What is being done (ticket, line, action, policy), not how it arrived | [03](03-data-model.md) |
| **Exactly once** | Each business action takes effect once, despite retries and duplicates | [06](06-reliability.md) |
| **Memo (decision memo)** | One row per ticket so it is decided once | `decisions` table; execute.py:56-71 |
| **Compare-and-set** | Update only if the state is still `pending`; the first decision wins | execute.py:365-368 |
| **Webhook** | World → us event: `approval.decided`, `refund.settled` | harness/webhooks.py |
| **Event key** | Business id of a webhook (`approval.decided:ap_1`) used for dedupe | webhooks.py:20-31 |
| **Router** | Maps product_id → live version and port | harness/router.py |
| **Version** | One running copy of the app (1.0.0, 1.1.0…) as its own process | harness/versions.py |
| **Blue-green** | Start the new version next to the old one, switch traffic atomically, keep the old one for in-flight work | versions.py + router.py:17-26 |
| **served_by_version** | Which version answered a delivery | router.py:35 |
| **Redeploy** | Ship current code as the next patch version mid-run | scripts/redeploy.py |
| **Run lock** | `var/run-active.lock`: blocks restarting the door mid-run | config.py:79-91; scripts/run_front_door.sh |
| **HOLD_RELEASE** | Pause before `mark_build_complete` for review | orders.py:175-206 |
| **Auto-release** | The hold ends by itself at 60% of the remaining build time | orders.py:113, 181 |
| **Build deadline** | The earliest of the phase's real limit and `world.expires_at` | orders.py:128-145 |
| **Stub guard** | Refuse to release a Halden build whose app reports `stub: true` | orders.py:49-58, 79-88 |
| **mark_build_complete / report_change_live** | World tools that tell Sim Hours a build or change is live | orders.py:79-96, 246-258 |
| **Virtual time** | The scenario clock (`virtual_now`); about 0.55 s real per virtual minute | NOTES.md:66 |
| **Ticket time** | The ticket's `created_at`, used to pick the policy version | app/execute.py:250-251 |
| **Policy version (v1, v2)** | Dated rule parameters; v2 comes from the change order | app/policy.py; `policy_versions` |
| **Facts** | Typed labels from the customer text; no amounts, no actions | app/extract.py:16-28 |
| **Extraction** | Text → Facts (keywords; optional model labels) | app/extract.py; app/model_extract.py |
| **decide()** | Pure function → Plan | app/decide.py:174 |
| **Plan / Effect** | The decision: a list of world actions with amounts | app/decide.py:70-96 |
| **Executor** | Runs a Plan's effects with keys | app/execute.py:88-169 |
| **Hand-off** | Internal note + `with_person`, no money | app/decide.py:124-128 |
| **Safe default** | When unsure, hand off (or ask the customer); never guess money | mold/halden-trail.yaml:57 |
| **R1-R12** | Halden's returns rules | notes/policy/returns.md |
| **Label fee** | $8 taken once per return when it isn't Halden's error (R5) | decide.py:336-338 |
| **Kit part (R12)** | Kit paid × part list ÷ sum of the kit's list prices | decide.py:109-115 |
| **Cents** | All money is integer US cents | app/worldapi.py:125-134 |
| **Discovery** | Interviewing the client's people and reading their docs | harness/discovery.py |
| **Persona** | One of the client's people (Rosa, Tomás, Ivy, Sam) | `view` → discovery.py:50-70 |
| **Mold** | The client's rules as data, with source and a default flag | mold/halden-trail.yaml |
| **Default flag** | `default: true` = invented by us, not confirmed | mold :67-73 |
| **Snapshot** | Read-only copy of the world's tools and `view` at order time | harness/world.py:194-237 |
| **Envelope** | The world's `{ok, data:{response}, error, grade}` wrapper | world.py:158-176 |
| **Fake world** | Local stand-in for Sim Hours, Halden services and relay | fake_world/ |
| **Shift replay** | A test that replays the change-order story on the fake world | tests/test_app.py:208-243 |
| **Event log** | Append-only `events.jsonl`, the source of evidence | harness/events.py |
| **Gate** | A check that must pass before release or switch | **none** (orders.py:166-167) |
| **Examiner** | A different model that checks the builder's work | **none** |
| **Holdout** | Test cases kept back from the builder to check it honestly | **none** |
| **Mutation (planted bug) test** | Insert a bug on purpose; the checks should catch it | **none** |
| **pass^k** | The chance that *all k* repeated trials pass; measures consistency | **none** measured; money tests repeat 5× (tests/test_decide.py:19) |
| **Stage loop** | Harness stages that build a product (discover → generate → check → deploy) | **none**; labels only |
| **Ledger** | Per-stage record of model, cost, inputs and outputs | **none** (empty placeholder removed in dabf61b) |
| **Model routing** | Choosing which model does which stage | **none** |
| **Model gateway** | Sim Hours' metered model endpoint, given in `submit_order` | stored, unused (front_door.py:69, 82) |
| **Consistency (axis)** | The same answer for a re-delivered case | grade: 7/7 in run 2 |
