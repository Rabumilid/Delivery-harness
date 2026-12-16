#!/usr/bin/env bash
# Public HTTPS for the front door. The ngrok authtoken stays in your ngrok config, never here.
set -euo pipefail
exec ngrok http 8700 --url https://afar-clicker-astronaut.ngrok-free.dev
