#!/bin/zsh
# Install (or reinstall) the background services for the current user. Safe to re-run.
#   com.finboard.server   dashboard + API on http://127.0.0.1:8765 (always on)
#   com.finboard.tick     prices, email, SMS, statements, Gmail labels, snapshot (every 5 min)
#   com.finboard.nightly  full price-history backfill (02:30 daily)
#   com.finboard.watch    real-time SMS (seconds) and Gmail (~30 s) ingestion (always on)
#
# Usage: scripts/install-services.sh [--stack v2|v3] [--db PATH] [--out DIR]
#   --stack  v2 (default: python -m finboard, data/finance.db) or v3 (python -m finboard.v3, data/finboard.db)
#   --db     database file for every service (rendered as FINBOARD_DB, so server, tick, nightly and watch agree)
#   --out    only render the plists into DIR (no launchctl): a dry run, used to check a switch or a rollback
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STACK=v2; DB=""; OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --stack) STACK="$2"; shift 2;;
    --db) DB="$2"; shift 2;;
    --out) OUT="$2"; shift 2;;
    *) echo "unknown option $1"; exit 2;;
  esac
done
case "$STACK" in
  v2) MODULE=finboard; DB="${DB:-$ROOT/data/finance.db}";;
  v3) MODULE=finboard.v3; DB="${DB:-$ROOT/data/finboard.db}";;
  *) echo "--stack must be v2 or v3"; exit 2;;
esac
case "$DB" in /*) ;; *) DB="$ROOT/$DB";; esac
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || { echo "No .venv found. Run scripts/setup.sh first."; exit 1; }
if [ -n "$OUT" ]; then
  mkdir -p "$OUT"
  for t in "$ROOT"/deploy/launchd/*.plist.template; do
    n=$(basename "$t" .plist.template)
    sed -e "s#{{ROOT}}#$ROOT#g" -e "s#{{PYTHON}}#$PY#g" -e "s#{{MODULE}}#$MODULE#g" -e "s#{{DB}}#$DB#g" "$t" > "$OUT/$n.plist"
  done
  echo "rendered $STACK plists (db $DB) into $OUT"; exit 0
fi
[ -f "$DB" ] || { echo "$DB does not exist (for v3: python -m finboard.v3 migrate first)"; exit 1; }
mkdir -p "$ROOT/logs" ~/Library/LaunchAgents
for old in com.finance.server com.finance.tick com.finance.nightly; do      # labels used by early versions
  launchctl bootout gui/$(id -u)/$old 2>/dev/null || true; rm -f ~/Library/LaunchAgents/$old.plist
done
# 1) render every plist first, so a failure while loading can never leave a mix of stacks on disk
LABELS=()
for t in "$ROOT"/deploy/launchd/*.plist.template; do
  n=$(basename "$t" .plist.template)
  sed -e "s#{{ROOT}}#$ROOT#g" -e "s#{{PYTHON}}#$PY#g" -e "s#{{MODULE}}#$MODULE#g" -e "s#{{DB}}#$DB#g" "$t" > ~/Library/LaunchAgents/$n.plist
  LABELS+=("$n")
done
# 2) reload each service: bootout, wait until launchd has really released the label, bootstrap (retried once).
#    Never abort halfway: failures are collected and reported at the end.
set +e
FAILED=()
for n in "${LABELS[@]}"; do
  launchctl bootout gui/$(id -u)/$n 2>/dev/null
  for i in {1..20}; do launchctl print gui/$(id -u)/$n >/dev/null 2>&1 || break; sleep 0.5; done
  if ! launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$n.plist 2>/dev/null; then
    sleep 2
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$n.plist || FAILED+=("$n")
  fi
done
launchctl list | grep com.finboard
if [ ${#FAILED[@]} -gt 0 ]; then
  echo "FAILED to load: ${FAILED[*]} (plists are rendered; re-run this script, or: launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<label>.plist)"
  exit 1
fi
echo
echo "Stack $STACK, database $DB"
echo "Dashboard: http://127.0.0.1:8765"
echo "For SMS import, grant Full Disk Access to this binary (System Settings > Privacy & Security > Full Disk Access):"
"$PY" -c "import os,sys; print('  ' + os.path.realpath(sys.executable))"
