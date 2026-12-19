#!/bin/sh
# Container entrypoint: maps the Sim Hours sandbox environment onto the harness settings, then serves
# the front door on 0.0.0.0:$PORT. No secrets are printed.
#   SIMHOURS_WORKDIR      all state (DB, events, product/checks repos, notes) lives here
#   SIMHOURS_MODEL_*      gateway models are added to the router automatically (registry.py)
#   SIMHOURS_BUDGET_USD   per-run model budget (router budget layers)
#   SIMHOURS_GIT_REMOTE   products are pushed here with plain git (gitprovider.make_provider)
set -eu
W="${SIMHOURS_WORKDIR:-/work}"
mkdir -p "$W/var" "$W/notes" "$W/conversations"
export HARNESS_VAR_DIR="${HARNESS_VAR_DIR:-$W/var}"
export HARNESS_DB="${HARNESS_DB:-$W/var/harness.db}"
export HARNESS_EVENTS="${HARNESS_EVENTS:-$W/events.jsonl}"
export HARNESS_NOTES_DIR="${HARNESS_NOTES_DIR:-$W/notes}"
export HARNESS_CONVERSATIONS_DIR="${HARNESS_CONVERSATIONS_DIR:-$W/conversations}"
export HARNESS_DOTENV="${HARNESS_DOTENV:-$W/.env}"
export FRONT_DOOR_PORT="${PORT:-8080}"
export FACTORY_MODE="${FACTORY_MODE:-1}"
if [ "${1:-serve}" = "serve" ]; then
  exec python -m uvicorn harness.front_door:app --host 0.0.0.0 --port "$FRONT_DOOR_PORT" --log-level info
fi
exec "$@"
