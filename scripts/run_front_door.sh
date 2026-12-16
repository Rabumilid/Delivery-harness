#!/usr/bin/env bash
# Start the front door on 127.0.0.1:$FRONT_DOOR_PORT (default 8700). Reads secrets from .env.
# Refuses while a Sim Hours run is active (var/run-active.lock): deploy fixes with
# scripts/redeploy.py (a new app version behind the router) instead. FORCE=1 overrides.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f var/run-active.lock ] && [ "${FORCE:-0}" != "1" ]; then
  echo "REFUSING: a run is active ($(cat var/run-active.lock)). Use scripts/redeploy.py, or FORCE=1." >&2
  exit 3
fi
PORT="${FRONT_DOOR_PORT:-$(grep -s '^FRONT_DOOR_PORT=' .env | cut -d= -f2)}"
exec uv run uvicorn harness.front_door:app --host 127.0.0.1 --port "${PORT:-8700}" --log-level info
