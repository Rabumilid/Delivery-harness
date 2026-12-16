# Verified Delivery Harness

MCP front door (Factory contract v1) for Sim Hours, in front of a deterministic refund-desk app
for the Halden Trail world.

## Run

1. Install deps: `uv sync`
2. Create `.env` (gitignored) from `.env.example` and set `SIMHOURS_SECRET`. The door logs a
   clear `ERROR: SIMHOURS_SECRET is missing` at startup and answers 401 until it is set
   (it re-reads `.env`, so adding the secret later needs only a restart to clear the warning).
3. Start the front door (127.0.0.1:8700): `./scripts/run_front_door.sh`
4. Start the tunnel in another terminal: `./scripts/run_tunnel.sh`
   (`ngrok http 8700 --url https://afar-clicker-astronaut.ngrok-free.dev`)
5. The URL registered in Sim Hours: `https://afar-clicker-astronaut.ngrok-free.dev/mcp`

## Switches (in `.env` or the environment)

| Variable | Default | Meaning |
|---|---|---|
| `RESPONSE_MODE` | `sse` | `sse`: SSE with keepalive pings on long calls. `json`: plain JSON responses. |
| `DELIVER_BUDGET_S` | `60` | deliver answers within this; unfinished work answers `deferred` and finishes in the background. |
| `FRONT_DOOR_PORT` | `8700` | local port of the front door. |

## Tests

`uv run pytest -q`

## Where things go

- `events.jsonl`: every inbound call, world call, decision, effect, release, switch.
- `notes/world_tools.json`, `notes/view.json`: read-only snapshot of the world, taken on each
  `submit_order` (tokens removed). Per order: `notes/worlds/<order_id>/`.
- `notes/payload_samples/<tool>/`: first 20 raw inbound payloads per tool
  (`deliver.<kind>` per delivery kind), tokens removed.
