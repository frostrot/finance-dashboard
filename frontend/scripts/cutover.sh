#!/bin/zsh
# UI cut-over (run ONLY as part of the v3 cut-over runbook, RULINGS N1; the user approved deleting the old UI).
#   1. builds and checks the new UI against the migrated database on a scratch port BEFORE anything is removed
#   2. removes the previous UI: frontend/index.html, src/app.js, src/styles.css, src/config.js, frontend/legacy/
#   3. makes app.html the permanent index.html and rebuilds dist
# Usage: frontend/scripts/cutover.sh <scratch-api-url, e.g. http://127.0.0.1:8796>   (an API already serving the migrated DB)
set -euo pipefail
API="${1:?usage: cutover.sh <scratch API url serving the migrated database>}"
FRONT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$FRONT/.." && pwd)"
OUT="$(mktemp -d)/dist"
cd "$FRONT"

echo "1/4 checks: typecheck, unit tests, mock contract, production default"
npx tsc --noEmit
npx vitest run
node scripts/validate-mock.mjs
node scripts/check-dist.mjs

echo "2/4 build into $OUT and check it against $API"
npx vite build --outDir "$OUT" --emptyOutDir
FINBOARD_API="$API" npx vite preview --outDir "$OUT" --port 8797 --strictPort &
PREVIEW=$!
trap 'kill $PREVIEW 2>/dev/null || true' EXIT
sleep 3
ERRS="$(cd "$ROOT/automation" && node tools/console-errors.mjs http://127.0.0.1:8797/)"
if [[ -n "$ERRS" ]]; then echo "$ERRS"; echo "console errors: cut-over stopped, nothing removed"; exit 1; fi
(cd "$ROOT/automation" && node tools/screenshot.mjs http://127.0.0.1:8797/ "$OUT/../cutover-overview.png" && \
  VIEWPORT=390x844 node tools/screenshot.mjs http://127.0.0.1:8797/ "$OUT/../cutover-phone.png" dark)
echo "   screenshots: $OUT/../cutover-overview.png, $OUT/../cutover-phone.png (look at them before continuing)"
kill $PREVIEW 2>/dev/null || true
read "ok?Continue and remove the previous UI? [y/N] "
[[ "$ok" == "y" ]] || { echo "stopped, nothing removed"; exit 1; }

echo "3/4 remove the previous UI and make app.html the index"
rm -f index.html src/app.js src/styles.css src/config.js
rm -rf legacy
mv app.html index.html
sed -i '' 's/input: "app.html",//' vite.config.ts
sed -i '' 's/if (html) { html.fileName = "index.html"; delete bundle\["app.html"\]; bundle\["index.html"\] = html; }/void html;/' vite.config.ts

echo "4/4 build frontend/dist (the server serves it from now on)"
npm run build
echo "done. Restart the server (scripts/install-services.sh) and check / and /api/health."
