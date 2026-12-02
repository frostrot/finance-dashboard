#!/bin/zsh
# Record a bank balance you've seen in your banking app; the dashboard rolls forward from the latest one.
#   scripts/set-balance.sh 125000.50                  (account = first entry of config.json "primary_accounts")
#   scripts/set-balance.sh 125000.50 "HDFC Bank xx1234"
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
exec .venv/bin/python -m finboard balance "${1:?usage: scripts/set-balance.sh <amount> [account name]}" ${2:+"$2"}
