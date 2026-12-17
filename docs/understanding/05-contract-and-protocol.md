# 05 · Contract and protocol

**Factory contract v1** is the interface Sim Hours expects from any factory: 4 tools on an MCP server. Our copy of the guide's key facts is notes/factory_contract_v1.md.

## The 4 tools

| Tool | Inputs (required) | Output | Deadline | How we meet it |
|---|---|---|---|---|
| `describe` | none | contract_version "1", name, version, repo_url, harnesses, models | 5 s | Static dict (front_door.py:42-52). Also answers relay `health`/`probe` items (relay.py:84-85) |
| `submit_order` | order_id, run_id, kind, client_name, request_text, world, virtual_now (product_id for a change; model_gateway) | accepted, product_id, message | 10 s; idempotent on order_id | Insert and return at once; work runs in the background (front_door.py:59-91). A repeat returns the first answer (:72-74). A change without product_id is refused (:75-77) |
| `order_status` | order_id | state, stage, note, release (a string such as "1.0.0") | 5 s; polled every ≤30 s | One row read (front_door.py:99-110). `release` is a string, fixed in 2002ec3 |
| `deliver` | product_id, request_id, kind, virtual_now, payload | request_id, status handled / deferred / rejected, served_by_version, summary ≤2000 | 60 s default; idempotent on request_id | Answers within `DELIVER_BUDGET_S` = 45 s, leaving 15 s for the relay. Unfinished work answers `deferred` and finishes in the background (front_door.py:147-198; config.py:35-38) |

The world tools we must call ourselves: `mark_build_complete {order_id, release{product_id, version, commit_sha, repo_url?, notes}}` (orders.py:66-96) and `report_change_live {order_id, version, commit_sha}` (orders.py:246-253). Over the relay we leave out `webhook_url` and `endpoints`, as the guide says (orders.py:73).

## MCP transport (protocol 2026-07-28, stateless)

- **Stateless Streamable HTTP**: no `initialize` handshake required, no session id; each POST to `/mcp` is a full JSON-RPC call. We build it with `stateless_http=True` (front_door.py:525-531; NOTES.md:4-6).
- **SSE vs JSON**: in SSE mode a long call gets keep-alive pings every 15 s, so proxies don't cut it (`RESPONSE_MODE`, config.py:29-32). Both modes pass test_both_response_modes.
- Sim Hours' HTTPS client still sends the legacy `initialize`. That is tested in test_legacy_initialize_flow_like_simhours (notes/factory_contract_v1.md:19).

## HTTPS vs Relay: which we run and why

| | HTTPS | Relay |
|---|---|---|
| Direction | Sim Hours → our public URL (`/mcp`) | We poll Sim Hours: `endpoint_inbox_next` → `endpoint_inbox_ack` → `endpoint_reply` |
| Needs | A public URL (ngrok) | `SIMHOURS_RELAY_URL` + `SIMHOURS_RELAY_KEY` (bearer) |
| Auth | Standard Webhooks signature on every request | The relay key on our connection. **Items are not signed** (notes/factory_contract_v1.md:56) |
| Status | TESTED LOCALLY only | VERIFIED LIVE: contract check, run 1, run 2 |

**Why the relay.** On 16 Dec, Sim Hours reported `endpoint_unreachable` at 12:09, 12:15 and 12:30 UTC, and no request reached the ngrok agent (NOTES.md:49, 75). The relay needs no public URL. ngrok was dropped in dabf61b.

**How the relay worker behaves** (harness/relay.py):
- 3 pollers. The relay allows at most 4 concurrent polls, so 3 leaves room for one overlap during a restart (:20).
- 8 s polls, staggered (:21, :171).
- The ack runs in parallel with the work, and the reply doesn't wait for the ack (:129, :157-159).
- A re-offered `message_id` gets its first output again (:136-143).
- On a transport error a poller reconnects with backoff up to 30 s. On `relay_too_many_polls` it retries on the same connection (:170-203).

## Authentication (HTTPS path)

- **Secret.** A `whsec_` value in `SIMHOURS_SECRET` or `SIMHOURS_SIGNING_SECRET`. The key is the base64 after `whsec_` (config.py:52-60).
- **Format (Standard Webhooks).** Headers `webhook-id`, `webhook-timestamp`, and `webhook-signature: v1,<base64 HMAC-SHA256 of "{id}.{timestamp}.{body}">`. Verified with the official `standardwebhooks` library (front_door.py:250-260).
- **Which form matched.** Standard Webhooks `v1`. Our own signed self-test logged `auth: "ok: standard-webhooks v1"` at 12:13 UTC (events.jsonl; NOTES.md:37). The brief's form (`Authorization: Bearer` + `X-SimHours-Signature: t=…,v1=<hex>`) is still accepted (front_door.py:263-286; test_legacy_form_still_accepted). *Unverified:* that any real Sim Hours request ever passed this check. All logged HTTPS calls were our own tests.
- **Freshness window.** 5 minutes. The library enforces it for Standard Webhooks; `SIGNATURE_TOLERANCE_S = 300` covers the legacy form (config.py:34; test_stale_timestamp).
- **`webhook-challenge`** is answered with `webhook-challenge-response` (front_door.py:359-372; test_challenge_answered).

## Webhooks: how approval.decided and refund.settled arrive

- **Over the relay (what happened live).** An inbox item of kind `webhook`. `webhook_envelope` digs out `{type, timestamp, data}` and the webhook id (relay.py:61-77). All 29 live webhooks came this way (`webhook_in` events, all `source: relay`).
- **Over HTTPS (built, unused).** `POST /hooks/<product_id>`, verified with that run's `world.webhook_secret` (front_door.py:408-429; test_https_world_webhook_route).
- **Dedupe**, both paths: first by webhook-id (`world_webhook_ids`), then by business event id, `approval.decided:<approval_id>` or `refund.settled:<refund_id>` (webhooks.py:20-31; store.py:258-273). A new event is forwarded to the live app as `request_id = event:<key>`, retried up to 29 times (webhooks.py:66-82).
- **Live proof.** The duplicate ap_1 had `new:false` (event 4933). There were 23 `refund.settled` events, each recorded once.

## Real world tools (from notes/worlds/halden-order-1/world_tools.json)

| Tool | Required arguments |
|---|---|
| helpdesk_get_ticket | ticket_id |
| helpdesk_reply / helpdesk_note | ticket_id, **text**, idempotency_key |
| helpdesk_set_status | ticket_id, status ∈ {open, waiting_on_customer, with_person, solved}, idempotency_key |
| helpdesk_customer_returns | customer, days |
| payments_get_order | order_id |
| payments_find_orders | **query** |
| payments_refund | order_id, line_id, amount, reason, idempotency_key |
| payments_credit | order_id, line_id, amount, **customer**, reason, idempotency_key |
| payments_exchange | order_id, line_id, **sku**, idempotency_key |
| payments_replacement | order_id, line_id, idempotency_key |
| payments_label | order_id, line_id, free, idempotency_key |
| teamchat_request_approval | channel, subject, amount, reason, idempotency_key |
| teamchat_get_approval / teamchat_post | approval_id / channel, text, idempotency_key |
| policy_list / policy_read | — / page_id |
| ask_person (factory token) | persona_id, question |
| mark_build_complete / report_change_live (factory) | order_id, release / order_id, version |

**How we fill them.** We never hard-code argument names. `worldapi.call` reads the tool's own schema and maps our meaning onto it through a synonym table (`body` → `text`, `customer` → `query`). It maps status values onto the enum and picks the first tool name offered from an alias list. A required argument we can't fill raises `Unfillable`, which leads to a hand-off with no money moved (app/worldapi.py:22-111). This saved the contract-check world, whose names differ (`payments_get`, `payments_issue_credit`; test_aliases_and_status_enum). notes/review.md:27-49 compares every executor call with the real schema.
