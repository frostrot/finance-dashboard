#!/bin/zsh
# Clean-install smoke test: a brand-new user's first minutes, without touching your config, data, Keychain or services.
# Uses this checkout's code with a throwaway home (example config, empty database, no watch folders, no Gmail) and a
# spare port, then checks that the server, the setup page and the main API answer, and that the pipeline runs on an
# empty database. Run after scripts/setup.sh. Used by CI.
#   scripts/smoke-install.sh [port]        (default 8799)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
PORT="${1:-8799}"
[ -x "$PY" ] || { echo "No .venv: run scripts/setup.sh first"; exit 1; }
[ -f "$ROOT/frontend/dist/index.html" ] || { echo "UI not built: cd frontend && npm ci && npm run build"; exit 1; }

HOME_DIR="$(mktemp -d -t finboard-smoke)"
SERVER_PID=""
cleanup() { [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null; rm -rf "$HOME_DIR"; }
trap cleanup EXIT

mkdir -p "$HOME_DIR/data" "$HOME_DIR/logs"
ln -s "$ROOT/frontend" "$HOME_DIR/frontend"
"$PY" - "$ROOT/config.example.json" "$HOME_DIR/config.json" <<'PY'
import json, sys
c = json.load(open(sys.argv[1]))
c["watch_folders"] = []          # never read the real ~/Downloads
json.dump(c, open(sys.argv[2], "w"), indent=2)
PY
export FINBOARD_HOME="$HOME_DIR" FINBOARD_DB="$HOME_DIR/data/finboard.db" FIN_PORT="$PORT"

fail() { echo "SMOKE FAIL: $*"; [ -f "$HOME_DIR/logs/server.log" ] && tail -20 "$HOME_DIR/logs/server.log"; exit 1; }

echo "1/5 empty database"
"$PY" -c "from finboard.store import pipeline; pipeline.connect()" || fail "could not create the schema"

echo "2/5 server on :$PORT"
"$PY" -m finboard.api.server > "$HOME_DIR/logs/server.log" 2>&1 &
SERVER_PID=$!
for i in {1..40}; do curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break; sleep 0.25; done
curl -sf "http://127.0.0.1:$PORT/api/health" | grep -q '"ok": *true' || fail "/api/health"

echo "3/5 setup page and API"
get() { curl -sf "http://127.0.0.1:$PORT$1" || fail "GET $1"; }
get /api/setup | "$PY" -c "import json,sys; d=json.load(sys.stdin); assert d['first_run'] is True, d; \
assert not d['profile']['employer'] and not d['profile']['self_names'], ('example placeholders leaked', d['profile'])" \
  || fail "/api/setup is not a clean first run"
for p in /api/overview /api/networth /api/cashflow /api/investments /api/spending; do get "$p" >/dev/null; done
get / | grep -qi '<!doctype html' || fail "dashboard page"
get / | grep -q 'UI not built' && fail "dashboard says UI not built"

echo "4/5 pipeline, backup and upgrade-check on the empty database"
"$PY" -m finboard resolve >/dev/null || fail "resolve"
"$PY" -m finboard snapshot >/dev/null || fail "snapshot"
"$PY" -m finboard verify >/dev/null || fail "verify"
"$PY" -m finboard backup >/dev/null || fail "backup"
ls "$HOME_DIR/data/backups/"finboard-*.db >/dev/null 2>&1 || fail "backup wrote no file"
"$PY" -m finboard upgrade-check --resolve >/dev/null || fail "upgrade-check"

echo "5/5 doctor"
"$PY" -m finboard doctor || fail "doctor reports a FAIL"
echo "SMOKE OK"
