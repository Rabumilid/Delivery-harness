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
