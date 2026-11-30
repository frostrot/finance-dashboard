#!/bin/zsh
# Record a bank balance you've seen in your banking app; the dashboard rolls forward from the latest one.
#   scripts/set-balance.sh 125000.50                  (account = first entry of config.json "primary_accounts")
#   scripts/set-balance.sh 125000.50 "HDFC Bank xx1234"
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
amt="${1:?usage: scripts/set-balance.sh <amount> [account name]}"
acct="${2:-$(.venv/bin/python -c "import json; p=json.load(open('config.json')).get('primary_accounts',{}); b,n=next(iter(p.items())); print(f'{b} Bank xx{n}')")}"
sqlite3 data/finance.db "INSERT OR REPLACE INTO account_balances VALUES('$acct','$(date +%Y-%m-%dT%H:%M:%S)',$amt,'bank','manual')"
echo "recorded $acct = $amt"
