#!/bin/zsh
# One-time setup. Safe to re-run. Creates .venv, installs the backend, prepares local folders and config.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[[ "$(uname)" == "Darwin" ]] || echo "warning: built for macOS (launchd, Keychain, Messages). Core parsing/analytics work elsewhere."

# Python 3.11+ (uv preferred: it fetches a suitable Python automatically)
if command -v uv >/dev/null; then
  [ -d .venv ] || uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -e "backend[dev]"
else
  PYBIN=$(command -v python3.12 || command -v python3.11 || true)
  [ -n "$PYBIN" ] || { echo "Need Python 3.11+. Install uv (brew install uv) or python@3.12, then re-run."; exit 1; }
  [ -d .venv ] || "$PYBIN" -m venv .venv
  .venv/bin/pip install -q -e "backend[dev]"
fi

# Dashboard UI: React + Vite (frontend/). The server serves frontend/dist when it exists, else the previous UI in
# frontend/legacy. Until the new UI is cut over to the v3 API, setup installs its dependencies but does not build
# dist, so a re-run never replaces the working UI. Cut-over: `cd frontend && npm run build`.
if command -v npm >/dev/null; then
  (cd frontend && npm ci --silent) || echo "UI dependency install failed: run 'cd frontend && npm ci'"
else
  echo "Node/npm not found: install Node 20+ (brew install node), then run 'cd frontend && npm ci && npm run build'"
fi

# Browser automation (optional): needs a Chromium browser (Brave/Chrome)
if command -v npm >/dev/null; then (cd automation && npm ci --silent) || echo "npm install failed (automation is optional)"; fi

mkdir -p data/{inbox,processed,failed,backups,seed,ref} logs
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
fi
echo "setup done. Next: edit config.json, store secrets in Keychain (README step 3), then scripts/install-services.sh"
