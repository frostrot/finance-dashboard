#!/bin/zsh
# Regenerate backend/requirements.lock: every Python package (direct and transitive) at an exact version with hashes,
# for every platform. Run after changing dependencies in backend/pyproject.toml, then re-run scripts/setup.sh.
#   scripts/lock-deps.sh            rewrite the lock (keeps current pins where they still satisfy pyproject.toml)
#   scripts/lock-deps.sh --upgrade  move every package to its newest allowed version
#   scripts/lock-deps.sh --check    exit 1 if the lock is out of date with pyproject.toml (CI)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
command -v uv >/dev/null || { echo "needs uv (brew install uv)"; exit 1; }
LOCK=backend/requirements.lock
ARGS=(backend/pyproject.toml --extra dev --universal --generate-hashes
      --no-header --quiet)
case "$1" in
  --upgrade) uv pip compile "${ARGS[@]}" --upgrade -o "$LOCK" ;;
  --check)
    TMP=$(mktemp); cp "$LOCK" "$TMP"
    uv pip compile "${ARGS[@]}" -o "$TMP"
    cmp -s "$LOCK" "$TMP" || { rm -f "$TMP"; echo "backend/requirements.lock is out of date: run scripts/lock-deps.sh and commit it"; exit 1; }
    rm -f "$TMP"; echo "lock up to date" ;;
  *) uv pip compile "${ARGS[@]}" -o "$LOCK" ;;
esac
