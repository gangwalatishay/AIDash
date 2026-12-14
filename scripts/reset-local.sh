#!/usr/bin/env bash
# Wipe the LOCAL AIDash development data and start fresh:
#   - drops and recreates the database named in backend/.env (DATABASE_URL), then runs migrations
#   - deletes backend/var/storage and backend/var/cache (uploaded files, Parquet snapshots, caches)
#   - clears the Redis database named in backend/.env (REDIS_URL), e.g. DB 3 — other Redis DBs are untouched
# Stop the app first (Ctrl+C in ./scripts/dev.sh). Asks for confirmation unless run with --yes.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENVF="$ROOT/backend/.env"
[ -f "$ENVF" ] || { echo "backend/.env is missing." >&2; exit 1; }

val() { grep -E "^$1=" "$ENVF" | tail -1 | cut -d= -f2- | tr -d '"' | tr -d "'"; }
DB_URL="$(val DATABASE_URL)"; DB_URL="${DB_URL:-postgresql+psycopg://localhost:5432/aidash}"
REDIS_URL="$(val REDIS_URL)"; REDIS_URL="${REDIS_URL:-redis://localhost:6379/0}"
DB_NAME="${DB_URL##*/}"; DB_NAME="${DB_NAME%%\?*}"
REDIS_DB="${REDIS_URL##*/}"; [[ "$REDIS_DB" =~ ^[0-9]+$ ]] || REDIS_DB=0
REDIS_HOSTPORT="${REDIS_URL#redis://}"; REDIS_HOSTPORT="${REDIS_HOSTPORT%%/*}"
REDIS_HOST="${REDIS_HOSTPORT%%:*}"; REDIS_PORT="${REDIS_HOSTPORT##*:}"; [ "$REDIS_PORT" = "$REDIS_HOST" ] && REDIS_PORT=6379

case "$DB_URL" in *localhost*|*127.0.0.1*) ;; *) echo "Refusing: DATABASE_URL is not a local database ($DB_URL)." >&2; exit 1;; esac
[ "$DB_NAME" = "aidash_test" ] && { echo "Refusing: that is the test database." >&2; exit 1; }

if lsof -nP -iTCP:8000 -sTCP:LISTEN >/dev/null 2>&1 || pgrep -f "python -m app.(worker|beat)" >/dev/null; then
  echo "AIDash still seems to be running (API on 8000, worker or beat). Stop it first (Ctrl+C in dev.sh)." >&2; exit 1
fi

echo "This permanently deletes local AIDash data:"
echo "  • PostgreSQL database '$DB_NAME' (all accounts, datasets, dashboards)"
echo "  • $ROOT/backend/var/storage and var/cache"
echo "  • Redis DB $REDIS_DB on $REDIS_HOST:$REDIS_PORT"
if [ "${1:-}" != "--yes" ]; then
  read -r -p "Type 'reset' to continue: " answer
  [ "$answer" = "reset" ] || { echo "Cancelled."; exit 1; }
fi

dropdb --if-exists --force "$DB_NAME"
createdb "$DB_NAME"
(cd "$ROOT/backend" && uv run --quiet python -m app.cli migrate)
rm -rf "$ROOT/backend/var/storage" "$ROOT/backend/var/cache"
redis-cli -h "$REDIS_HOST" -p "$REDIS_PORT" -n "$REDIS_DB" flushdb >/dev/null
echo "✓ Clean slate. Start the app with ./scripts/dev.sh and create a new account."
