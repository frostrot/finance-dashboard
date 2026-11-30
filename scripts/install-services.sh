#!/bin/zsh
# Install (or reinstall) the three background services for the current user. Safe to re-run.
#   com.finboard.server   dashboard + API on http://127.0.0.1:8765 (always on)
#   com.finboard.tick     prices, email, SMS, statements, Gmail labels, snapshot (every 5 min)
#   com.finboard.nightly  full price-history backfill (02:30 daily)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || { echo "No .venv found. Run scripts/setup.sh first."; exit 1; }
mkdir -p "$ROOT/logs" ~/Library/LaunchAgents
for old in com.finance.server com.finance.tick com.finance.nightly; do      # labels used by early versions
  launchctl bootout gui/$(id -u)/$old 2>/dev/null || true; rm -f ~/Library/LaunchAgents/$old.plist
done
for t in "$ROOT"/deploy/launchd/*.plist.template; do
  n=$(basename "$t" .plist.template)
  sed -e "s#{{ROOT}}#$ROOT#g" -e "s#{{PYTHON}}#$PY#g" "$t" > ~/Library/LaunchAgents/$n.plist
  launchctl bootout gui/$(id -u)/$n 2>/dev/null || true
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$n.plist
done
launchctl list | grep com.finboard || true
echo
echo "Dashboard: http://127.0.0.1:8765"
echo "For SMS import, grant Full Disk Access to this binary (System Settings > Privacy & Security > Full Disk Access):"
"$PY" -c "import os,sys; print('  ' + os.path.realpath(sys.executable))"
