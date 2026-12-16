#!/usr/bin/env bash
# Start the front door on 127.0.0.1:$FRONT_DOOR_PORT (default 8700). Reads secrets from .env.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${FRONT_DOOR_PORT:-$(grep -s '^FRONT_DOOR_PORT=' .env | cut -d= -f2)}"
exec uv run uvicorn harness.front_door:app --host 127.0.0.1 --port "${PORT:-8700}" --log-level info
