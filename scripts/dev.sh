#!/usr/bin/env bash
# Start the whole local stack in ONE terminal: API, background worker, scheduler and web app.
# Output is prefixed per process. Press Ctrl+C once to stop everything.
#
#   ./scripts/dev.sh                 # API on 8000, web on 5173
#   API_PORT=8001 WEB_PORT=5180 ./scripts/dev.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-5173}"

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ---- preflight -------------------------------------------------------------------------------
command -v uv  >/dev/null || fail "uv is not installed (https://docs.astral.sh/uv/)."
command -v npm >/dev/null || fail "npm is not installed (Node 22+)."
[ -f "$ROOT/backend/.env" ] || fail "backend/.env is missing. See the local run guide, step 2.1."
if command -v pg_isready >/dev/null; then pg_isready -q || fail "PostgreSQL is not running (try: brew services restart postgresql@14)."; fi
if command -v redis-cli  >/dev/null; then redis-cli ping >/dev/null 2>&1 || fail "Redis is not running (try: brew services restart redis)."; fi
for port in "$API_PORT" "$WEB_PORT"; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    lsof -nP -iTCP:"$port" -sTCP:LISTEN | awk 'NR>1{print "   " $1 " (PID " $2 ")"}' | sort -u
    fail "Port $port is already in use by the process above. Stop it (kill <PID>) or choose another port."
  fi
done

say "→ Python packages";   (cd "$ROOT/backend" && uv sync --quiet)
say "→ Database migrations"; (cd "$ROOT/backend" && uv run --quiet python -m app.cli migrate)
if [ ! -d "$ROOT/web/node_modules" ]; then say "→ Web packages"; (cd "$ROOT/web" && npm ci --no-audit --no-fund); fi

# ---- run -------------------------------------------------------------------------------------
trap 'trap - INT TERM EXIT; echo; say "Stopping…"; kill 0 2>/dev/null; wait 2>/dev/null; exit 0' INT TERM EXIT

prefix() { awk -v p="$1" '{ print p $0; fflush() }'; }

(cd "$ROOT/backend" && exec uv run uvicorn app.main:app --reload --port "$API_PORT") 2>&1 | prefix $'\033[34m[api]   \033[0m ' &
(cd "$ROOT/backend" && exec uv run python -m app.worker) 2>&1 | prefix $'\033[35m[worker]\033[0m ' &
(cd "$ROOT/backend" && exec uv run python -m app.beat)   2>&1 | prefix $'\033[33m[beat]  \033[0m ' &
(cd "$ROOT/web" && API_URL="http://localhost:$API_PORT" exec npm run dev -- --port "$WEB_PORT" --strictPort) 2>&1 \
  | prefix $'\033[32m[web]   \033[0m ' &

for _ in $(seq 1 60); do curl -sf "http://localhost:$API_PORT/api/healthz" >/dev/null 2>&1 && break; sleep 1; done
for _ in $(seq 1 60); do curl -sf "http://localhost:$WEB_PORT/" >/dev/null 2>&1 && break; sleep 1; done
echo
say "✓ AIDash is running →  http://localhost:$WEB_PORT      (API: http://localhost:$API_PORT, Ctrl+C stops everything)"
echo
wait
