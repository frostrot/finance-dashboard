#!/bin/zsh
# One command from a fresh clone to a running dashboard. Safe to re-run.
#   1. checks the prerequisites (uv or Python 3.11+, Node 20.19+) and prints the fix for anything missing
#   2. scripts/setup.sh            venv, pinned packages, UI build, data/ logs/ config.json, privacy hook
#   3. on an existing database:    a backup, then upgrade-check (this code's schema on a COPY of the database)
#   4. scripts/install-services.sh the four launchd agents (dashboard + API, watch, tick, nightly)
#   5. waits for http://127.0.0.1:8765/api/health, runs `finboard doctor`, opens the setup page in the browser
#
# Usage: scripts/install.sh [--db PATH] [--no-services] [--no-open] [--force]
#   --db PATH      database file (default data/finboard.db), passed on to install-services.sh
#   --no-services  stop after step 3 (no launchd changes, nothing opened): CI and trying a clone side by side
#   --no-open      don't open the browser
#   --force        install the services even though they currently run another checkout of finboard
# The individual scripts stay usable on their own; AGENTS.md is the step-by-step runbook.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
DB=""; SERVICES=1; OPEN=1; FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --db) DB="$2"; shift 2;;
    --no-services) SERVICES=0; shift;;
    --no-open) OPEN=0; shift;;
    --force) FORCE=1; shift;;
    -h|--help) sed -n '2,15p' "$ROOT/scripts/install.sh" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "unknown option $1 (see scripts/install.sh --help)"; exit 2;;
  esac
done
DB="${DB:-$ROOT/data/finboard.db}"
case "$DB" in /*) ;; *) DB="$ROOT/$DB";; esac
export FINBOARD_DB="$DB"
URL="http://127.0.0.1:8765"
IS_MAC=0; [[ "$(uname)" == "Darwin" ]] && IS_MAC=1
step() { echo; echo "==> $*"; }

# --- 1. prerequisites -----------------------------------------------------------------------------------------------
step "1/5 prerequisites"
MISSING=()
if ! command -v uv >/dev/null; then
  PYBIN=$(command -v python3.13 || command -v python3.12 || command -v python3.11 || true)
  [ -n "$PYBIN" ] && echo "uv not found: using $PYBIN (uv is recommended: brew install uv)" || MISSING+=(uv)
fi
if ! command -v node >/dev/null || ! command -v npm >/dev/null; then
  MISSING+=(node)
elif ! node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>20||(a==20&&b>=19)?0:1)' 2>/dev/null; then
  echo "Node $(node --version 2>&1 | head -1) is too old or does not start: Vite needs Node 20.19+."
  echo "Fix: brew upgrade node (or brew reinstall node), or use nvm/fnm with frontend/.nvmrc. Then re-run."
  exit 1
fi
if [ ${#MISSING[@]} -gt 0 ]; then
  echo "Missing: ${MISSING[*]}"
  if command -v brew >/dev/null; then echo "Install with: brew install ${MISSING[*]}"
  else echo "Install Homebrew from https://brew.sh, then: brew install ${MISSING[*]}"; fi
  echo "Then re-run scripts/install.sh."
  exit 1
fi
[ $IS_MAC = 1 ] || { echo "Not macOS: installing without services (launchd, Keychain and SMS are macOS only)."; SERVICES=0; OPEN=0; }

# Services run one checkout's code. Refuse to silently move them from another checkout (a second clone, a worktree).
PLIST=~/Library/LaunchAgents/com.finboard.server.plist
if [ $SERVICES = 1 ] && [ -f "$PLIST" ] && ! grep -qF "$ROOT/" "$PLIST"; then
  OTHER=$(grep -o '/[^<]*/\.venv/bin/python' "$PLIST" | head -1 | sed 's#/\.venv/bin/python$##')
  if [ $FORCE = 0 ]; then
    echo "The finboard services currently run another checkout: ${OTHER:-see $PLIST}"
    echo "Installing here would switch them (and their database) to $ROOT."
    echo "To set up this checkout without touching them: scripts/install.sh --no-services"
    echo "To switch on purpose:                          scripts/install.sh --force"
    exit 1
  fi
  echo "--force: switching the services from ${OTHER:-another checkout} to $ROOT"
fi
echo "ok"

# --- 2. setup ---------------------------------------------------------------------------------------------------------
step "2/5 setup (venv, packages, dashboard UI, config)"
FINBOARD_SKIP_DOCTOR=1 scripts/setup.sh
PY="$ROOT/.venv/bin/python"

# --- 3. existing database: back up, then check the upgrade on a copy --------------------------------------------------
step "3/5 database"
if [ -f "$DB" ]; then
  echo "existing database $DB"
  "$PY" -m finboard backup --label pre-install
  if ! "$PY" -m finboard upgrade-check "$DB"; then
    echo "upgrade-check failed: this code can't open the database safely. The services were not changed."
    echo "Report the 'problem' lines above; see AGENTS.md, 'Upgrading an existing install'."
    exit 1
  fi
else
  echo "no database yet: it is created empty when the services start"
fi

if [ $SERVICES = 0 ]; then
  echo
  "$PY" -m finboard doctor || true
  echo
  DBARG=""; [ "$DB" = "$ROOT/data/finboard.db" ] || DBARG=" --db $DB"
  echo "install done, without services. Start them with: scripts/install-services.sh$DBARG"
  exit 0
fi

# --- 4. services ------------------------------------------------------------------------------------------------------
step "4/5 services"
scripts/install-services.sh --db "$DB"
echo -n "waiting for the dashboard"
for i in {1..60}; do
  curl -sf "$URL/api/health" 2>/dev/null | grep -q '"ok": *true' && { echo " up"; break; }
  echo -n "."; sleep 0.5
done
curl -sf "$URL/api/health" >/dev/null 2>&1 || { echo; echo "The dashboard did not answer on $URL: see $ROOT/logs/server.log"; }

# --- 5. doctor and the setup page -------------------------------------------------------------------------------------
step "5/5 doctor"
DOCTOR=0
"$PY" -m finboard doctor || DOCTOR=$?
echo
if [ $DOCTOR = 0 ]; then
  echo "finboard is installed. Gmail, identity and SMS warnings above are expected until the setup page is done."
else
  echo "doctor reports a FAIL above: fix it (each line prints how), then re-run scripts/install.sh."
fi
echo "Next: finish the setup page at $URL (Gmail, identity, SMS, profile, first sync)."
if [ $OPEN = 1 ] && [ -z "${CI-}" ]; then
  open "$URL" 2>/dev/null || true
fi
exit $DOCTOR
