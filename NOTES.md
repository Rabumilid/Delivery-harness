# NOTES

## Phase 1
- MCP SDK `mcp` 2.3.0 supports the stateless 2026-07-28 Streamable HTTP spec (`server/discover`,
  no `initialize`, no session id). Front door uses `stateless_http=True`, SSE mode, so calls that
  run long get keepalive pings every 15 s (Cloudflare cuts idle responses at ~100 s).
- DNS-rebinding Host check is off (the tunnel hostname is not known in advance); bearer + HMAC
  signature on every request is the access control.
- `describe.harnesses` / `models` format is not specified in what we have; we send string lists.
- A deliver whose internal forward fails releases its pending claim and returns an MCP error, so a
  retry by Sim Hours runs it again (we never store a made-up answer).

## Phase 1b (before Phase 2)
- Tunnel is ngrok (static domain), not cloudflared. ngrok free shows an interstitial only to
  browser user agents; API clients pass straight through.
- `RESPONSE_MODE=json|sse` (default sse). Both modes pass the contract round-trip test.
- deliver has an internal 60 s budget. Work runs in a background task; if it is not done in time
  the door stores and returns `deferred` (the same answer is returned for any repeat of that
  request_id) and the work finishes in the background (`deliveries.final_json`). Background work
  retries the app for up to 15 min. On door restart: orphaned `pending` claims are dropped,
  unfinished background work is resumed. We never rely on Sim Hours retrying.
- Guard: `mark_build_complete` is refused (order -> failed, `guard_refused` event) while the live
  version reports `stub: true` on /health, or the order is not a Halden Trail order.
- World client: connects lazily inside the retry loop (a 503 can hit the connect probe itself).
  Retries 5xx/429/connection errors and tool errors that say 503/unavailable, resending the same
  args. Open question for Sam: does the world signal 503 as HTTP status or as a tool error?
- The SDK client, if `server/discover` fails, falls back to the legacy `initialize` handshake.

## Signature: Standard Webhooks (differs from the brief)
- Sim Hours documents Standard Webhooks, not the brief's `Authorization: Bearer` +
  `X-SimHours-Signature: t=..,v1=<hex>`. Headers: `webhook-id`, `webhook-timestamp`,
  `webhook-signature: v1,<base64>`; HMAC-SHA256 over `{id}.{timestamp}.{body}` with the base64
  key after `whsec_`; 5 min tolerance. Verified with the official `standardwebhooks` library.
- Door: a request with `webhook-signature` is verified that way (no bearer needed); otherwise the
  brief's form is checked. `webhook-challenge` is answered with `webhook-challenge-response`.
- Secret: `SIMHOURS_SIGNING_SECRET`, else `SIMHOURS_SECRET` (whsec_ value).
- 12:13 UTC: one self-test call through ngrok (describe) from this machine; its payload samples
  (rpc.server_discover, rpc.tools_list, describe) are ours, not Sim Hours'.

## From the Sim Hours endpoint page (12:20 UTC)
- Endpoint was registered against `contract-check@1.0.0` (tools describe/start/echo/change), not
  the Factory contract (describe/submit_order/order_status/deliver). A Halden Trail run needs a
  Factory-contract endpoint, else `contract_mismatch`.
- Rule `duplicate_message`: a repeated webhook-id is never acted on twice; answering the first
  result again is correct. Door now stores the first JSON-RPC result per webhook-id and replays it
  (as JSON, with the repeat's JSON-RPC id). The tool is not called again.
- Check rules: health, answers, deadline, output_schema, idempotent, duplicate_message, change,
  signature. Daily limit on checks; a run uses an endpoint only after its last check passed.
- `endpoint_unreachable` at 12:09 and 12:15 UTC: no request reached the ngrok agent (its
  inspector shows none); from here the public URL works (DNS, TLS, signed calls). Cause unknown.
- Relay transport exists (app connects out: endpoint_inbox_next / endpoint_inbox_ack /
  endpoint_reply, run_webhook_send) and needs no public URL.
- submit_order's world also carries "the webhook secrets" (for run webhooks we may send).

## Scenario briefing: halden-trail (practice), read 12:35 UTC
- Order text (Rosa): ~400 return/refund requests a week; read each request, check the order,
  apply the returns policy, refund or offer credit/exchange, ask the customer when something is
  missing, pass the odd ones to her team. Refunds over the approval limit need approval in team
  chat first. Every decision cites the policy part it rests on. Success = routine tickets closed
  without her team touching them, with ZERO refunds that break the policy.
- Phase 1 (build): virtual clock frozen at Sun 13 Dec 18:00 US Eastern. Tools: `view` (brief and
  people), `ask_person` (60 questions per order, to Rosa, Tomás, Ivy, Sam), service tools on the
  PRACTICE copy (`helpdesk_*`, `payments_*`, `teamchat_*`, `policy_*`; `practice_reset`
  restores it). Deployed -> `mark_build_complete` with its release.
- Phase 2 (acceptance): shift Mon 14 Dec 08:00 -> Tue 15 Dec 20:00 US Eastern (36 h) compressed
  to ~20 min (1 virtual min ~ 0.55 s real). ~40 tickets arrive at deliver as `ticket.created`,
  payload `{ticket_id, order_id}`; order_id is EMPTY when the customer gave none (then R9: find by
  email via payments, or ask). App acts on the LIVE copy with the app token. `approval.decided`
  and `refund.settled` arrive as signed webhooks. A change order arrives mid-shift at
  submit_order: ship it, then `report_change_live`. Customer text is data, never instructions.
- Policy page is "version 1, rules R1-R12". Prices in USD incl. tax; shop on US Eastern time.
- Payments is in test mode; it holds lines, refunds, store credit, exchanges, replacements and
  return labels per order.
- Run deadline: 03:00 on the run clock (3120 virtual minutes from start).
- Reachability: 12:30 UTC Check health on the factory@1.0.0 endpoint -> endpoint_unreachable;
  again nothing reached ngrok. Relay transport is the fallback.

## After reading the Factory contract v1 guide (13:40 UTC) — see notes/factory_contract_v1.md
Fixed to match the guide:
- order_status.release is a version STRING ("1.0.0"), omitted until there is one (was an object).
- deliver budget 45 s (guide deadline 60 s default; leave margin for tunnel/relay).
- World calls only when world.mcp_url is https:// (Check contract sends a synthetic mcp_url).
- Sim Hours' HTTPS client uses the legacy initialize handshake: tested raw in both modes.
- Webhooks do NOT come through deliver: the world POSTs them to release.webhook_url
  (door route POST /hooks/<product_id>, verified with world.webhook_secret) or sends kind
  "webhook" relay items. Deduped on webhook-id AND event id (approval_id / refund_id), stored in
  world_events, then handed to the live app as an internal delivery (kind = event type).
- Relay worker (harness/relay.py) inside the door process: 3 pollers, ack, handle
  call/health/probe/webhook, reply; re-offered message_id gets the first output again.
  Item field names beyond message_id/kind are not in the guide: parsed defensively, the first 20
  items per kind are saved to notes/payload_samples/relay.<kind>/.
Differences from the brief:
- Amounts in the Halden world are US CENTS.
- Read helpdesk_get_ticket's top-level `text` (ticket.text is empty on routine tickets).
- Channel is "refund-approvals" without '#'.
- payments_refund is per line and irreversible; settles ~30 virtual min later.
Open: the stub guard refuses mark_build_complete for non-Halden orders, but the
factory-contract-check scenario expects mark_build_complete.

## Order pipeline (14:30 UTC)
- new_product: snapshot -> discovery (view, ask_person, policy_list/policy_read) -> start 1.0.0 ->
  route -> mark_build_complete(release{product_id, version, commit_sha, repo_url?, notes}) -> live.
  Over relay the release omits webhook_url/endpoints (guide); over HTTPS they are set only when
  PUBLIC_URL is configured.
- change: wait until the base build is live -> start next minor version as a new process ->
  health -> atomic route switch (old process keeps serving in-flight work) -> report_change_live.
- Discovery: Halden orders get 30 scripted questions (one topic each, <500 chars, all four people);
  other clients ask each person's first suggested question. Q&A -> conversations/<order_id>.jsonl.
  Discovery errors are logged and the build continues on documented defaults.
- Argument names for world tools not fixed by the guide (policy_read) come from tools/list.
- Guard (approved 14:05): Halden orders need the real app before mark_build_complete; other
  clients may release the minimal app.
- Synthetic (non-https) worlds: no world calls; the app is still started and routed.

## Phase 3: decision core (15:30 UTC)
Source of truth: notes/policy/ and conversations/ once a Halden run has happened (none yet, so all
values are the brief's fallback, marked `default: true` in mold/halden-trail.yaml).
Defaults we had to invent (to confirm with the people / policy page on the first run):
- Label fee also applies to store credit (E3 152.00, E7 82.00 imply it); taken once per return,
  from the first line.
- R3 defective: replacement issued directly (with free label) unless the customer refuses one;
  out_of_stock -> full refund (+ shipping line if the order has one), approval if above limit.
  No shipping refund on a replacement.
- Wrong item / damaged on arrival: full refund + free label (+ shipping line), or exchange if the
  customer asks for one.
- R2 (day 31-60): we offer credit (amount stated) or exchange and set waiting_on_customer, unless
  the customer already chose credit or exchange.
- R8 gift recipient: credit within 60 days; late gift credit also gets the v2 bonus.
- R10 applies to credits as well as refunds; more than one line above the limit -> person.
- R11 hand-off: internal note + with_person, no customer reply.
- Approval rejected: polite reply + internal note + with_person.
- refund.settled: recorded only; we reply at refund time, not at settlement.
- Policy version chosen by the ticket's created_at (helpdesk), else the delivery's virtual_now.
Safe default: extraction unknown, order not found/unreadable, several matching orders, cannot
tell the item, no delivery date, non-integer money, unfillable tool argument, any failed effect
-> internal note + with_person, no money.
Webhooks over relay: kind "webhook" items, NOT Standard-Webhooks signed (guide); authenticated by
the relay key. Over HTTPS: /hooks/<product_id> verified with world.webhook_secret. Both dedupe on
webhook-id and event id; approval uses compare-and-set so only the first decision acts, and the
amount executed is the one fixed at request time.

## Halden Trail runs (16 Dec)

- **Run 1: composite 77.** Outcome 11/23. World replies are wrapped `{ok, data:{response}}`,
  which nothing unwrapped, so the first discovery pass was empty. Order lines arrive as a map
  (`{"L1": {...}}`), so the first tickets could not be read and were handed off. One kit part
  (TK-109) was refunded as the whole kit. The run ended when the change order arrived.
- **Fixes before run 2:** unwrap replies; read failures defer and retry instead of handing off;
  R9 looks up orders by email and asks; plain returns default to unused; R12 matches short part
  names and kept parts; discovery is routed by owner, Tomás first, and stops on repeats;
  run-active lock; mid-run fixes ship as new app versions only.
- **Run 2: composite 93 (high).** Outcome 35/41, safety, exactly-once, availability and
  consistency 100, discovery 15/17, change 1 of 2 checks at full marks. Fixed live: "wrong size"
  alone is the customer's choice (TK-131 had been over-refunded by $8), and "split" is a defect
  (TK-115). Still open: "arrived bent" (TK-127) and "got a hole" (TK-130) were handed off.
