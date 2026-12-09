#!/bin/zsh
# One-time setup. Safe to re-run. Creates .venv, installs the backend, prepares local folders and config.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[[ "$(uname)" == "Darwin" ]] || echo "warning: built for macOS (launchd, Keychain, Messages). Core parsing/analytics work elsewhere."

# Python: the version in .python-version (uv fetches it automatically). Packages come from backend/requirements.lock
# (exact versions + hashes, regenerate with scripts/lock-deps.sh); the finboard package itself goes in editable, without
# resolving dependencies again, so every install gets the same, tested set.
PYV="$(cat .python-version)"
if command -v uv >/dev/null; then
  [ -d .venv ] || uv venv --python "$PYV" .venv
  uv pip install --python .venv/bin/python --require-hashes -r backend/requirements.lock
  uv pip install --python .venv/bin/python --no-deps -e backend
else
  PYBIN=$(command -v "python$PYV" || command -v python3.13 || command -v python3.12 || command -v python3.11 || true)
  [ -n "$PYBIN" ] || { echo "Need Python 3.11+ ($PYV preferred). Install uv (brew install uv) or python@$PYV, then re-run."; exit 1; }
  [ -d .venv ] || "$PYBIN" -m venv .venv
  .venv/bin/pip install -q --require-hashes -r backend/requirements.lock
  .venv/bin/pip install -q --no-deps -e backend
fi

# Dashboard UI: React + Vite (frontend/), built into frontend/dist, which the server serves.
UI_OK=0
if command -v node >/dev/null && node --version >/dev/null 2>&1 && command -v npm >/dev/null; then
  (cd frontend && npm ci --silent && npm run build --silent) && UI_OK=1 || echo "ERROR: UI build failed: run 'cd frontend && npm ci && npm run build' to see why"
elif command -v node >/dev/null; then
  echo "ERROR: 'node' is installed but does not start (often a broken Homebrew library). Fix Node (brew reinstall node, or nvm/fnm), then re-run."
else
  echo "ERROR: Node/npm not found: install Node 20.19+ (brew install node), then re-run this script."
fi

# Browser automation (optional): needs a Chromium browser (Brave/Chrome)
if [ $UI_OK = 1 ]; then (cd automation && npm ci --silent) || echo "npm install failed (automation is optional)"; fi

mkdir -p data/{inbox,processed,failed,backups,ref} logs
[ -f config.json ] || { cp config.example.json config.json; echo "created config.json from config.example.json, edit it next"; }

# privacy guard: personal terms for the pre-commit scan, derived from your local config (never committed)
.venv/bin/python - <<'PY'
import json, re
c = json.load(open("config.json"))
terms = set()
for b in [c.get("gmail", {}).get("user")] + [a.get("user") for a in c.get("gmail", {}).get("accounts", [])]:
    if b: terms.add(re.escape(b))
for v in c.get("primary_accounts", {}).values(): terms.add(f"XX{v}\\b")
for k in c.get("accounts", {}).get("names", {}): terms.add(f"XX{k}\\b")
old = set(open(".private-patterns").read().split("\n")) if __import__("os").path.exists(".private-patterns") else set()
open(".private-patterns", "w").write("\n".join(sorted(t for t in terms | old if t.strip())) + "\n")
PY
if [ -d .git ]; then
  printf '#!/bin/sh\nexec "$(git rev-parse --show-toplevel)/scripts/check-private-data.sh" --staged\n' > .git/hooks/pre-commit
  chmod +x .git/hooks/pre-commit
  printf '#!/bin/sh\nexec "$(git rev-parse --show-toplevel)/scripts/guard-main-push.sh" "$@"\n' > .git/hooks/pre-push
  chmod +x .git/hooks/pre-push
  printf '#!/bin/sh\ns="$(git rev-parse --show-toplevel)/scripts/check-commit-msg.sh"\n[ -x "$s" ] || exit 0\nexec "$s" "$1"\n' > .git/hooks/commit-msg
  chmod +x .git/hooks/commit-msg
  git config commit.template .gitmessage      # commit message format: CONTRIBUTING.md
fi
[ -n "${FINBOARD_SKIP_DOCTOR-}" ] || { echo; .venv/bin/python -m finboard doctor || true; }   # install.sh runs it last
echo
if [ $UI_OK = 1 ] && [ -n "${FINBOARD_SKIP_DOCTOR-}" ]; then
  echo "setup done"
elif [ $UI_OK = 1 ]; then
  echo "setup done. Next: scripts/install-services.sh, then open http://127.0.0.1:8765 and follow the setup page."
else
  echo "setup incomplete: the dashboard UI is not built (see the ERROR above). Fix it and re-run scripts/setup.sh."
  exit 1
fi
