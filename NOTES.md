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
