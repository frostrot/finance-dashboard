#!/bin/zsh
# Privacy guard (runs as the git pre-commit hook). Fails if personal files or personal strings would be committed.
#   --staged   check only what is staged (hook mode)      default: check every tracked file
cd "$(git rev-parse --show-toplevel)" || exit 1
if [[ "$1" == "--staged" ]]; then files=("${(@f)$(git diff --cached --name-only --diff-filter=ACM)}"); else files=("${(@f)$(git ls-files)}"); fi
fail=0
for f in $files; do
  [[ -z "$f" ]] && continue
  if [[ "$f" == config.json || "$f" == data/* || "$f" == logs/* || "$f" == automation/profile/* || "$f" == .private-patterns || "$f" =~ '\.(db|sqlite|pdf|xlsx|csv|log)$' ]]; then
    echo "BLOCKED (personal file): $f"; fail=1; continue
  fi
done
generic='[A-Z]{5}[0-9]{4}[A-Z]|[A-Za-z0-9._%+-]+@(gmail|yahoo|outlook|hotmail|icloud|proton)\.(com|me|in)'
for f in $files; do
  [[ -z "$f" || ! -f "$f" ]] && continue
  hits=$(grep -n -I -E "$generic" "$f" 2>/dev/null | grep -v -E "example|you@|your\.name|name@|user@|PRIVACY-OK")
  [[ -f .private-patterns ]] && hits+=$'\n'$(grep -n -I -i -E -f .private-patterns "$f" 2>/dev/null)
  hits=${hits##$'\n'}; if [[ -n "${hits//[[:space:]]/}" ]]; then echo "PERSONAL DATA in $f:"; echo "$hits" | head -5 | sed 's/^/    /'; fail=1; fi
done
(( fail )) && { echo "\nCommit blocked. Move personal values into config.json / data/ (both git-ignored)."; exit 1; }
echo "privacy check passed"; exit 0
