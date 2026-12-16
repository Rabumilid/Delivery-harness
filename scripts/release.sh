#!/usr/bin/env bash
# Manual release of a held Halden build: ./scripts/release.sh [order_id]
# With no order_id, releases every order currently in review_hold.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ $# -ge 1 ]; then ids="$1"; else
  ids=$(python3 -c "import sqlite3;print(' '.join(r[0] for r in sqlite3.connect('var/harness.db').execute(\"SELECT order_id FROM orders WHERE stage='review_hold'\")))" 2>/dev/null || true)
fi
[ -n "${ids:-}" ] || { echo "no order is on hold"; exit 1; }
for id in $ids; do touch "var/release-$id.go"; echo "released $id (mark_build_complete follows within ~1 s)"; done
