#!/bin/zsh
# Add a Gmail account as a data feeder (merged into the same net worth).
# The app password must be created while signed in to THAT account: https://myaccount.google.com/apppasswords
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
read "addr?Gmail address: "
read "label?Short label for this mailbox (e.g. me, family): "
read "investor?Whose investments arrive here? A name if not yours (blank = yours): "
read "org?Label and archive money mail in this mailbox too? [Y/n]: "
echo "Paste the 16-character app password (input hidden):"; read -s "pw?"; echo
security add-generic-password -U -s finboard-gmail -a "$addr" -T /usr/bin/security -w "$pw"; unset pw
.venv/bin/python - "$addr" "$label" "$investor" "$org" <<'PY'
import json, sys
addr, label, investor, org = sys.argv[1:5]
c = json.load(open("config.json")); g = c.setdefault("gmail", {})
if not g.get("user"):
    g["user"] = addr
elif addr != g["user"]:
    box = next((a for a in g.setdefault("accounts", []) if a["user"] == addr), None)
    if box is None:
        box = {"user": addr}
        g["accounts"].append(box)
    box["label"] = label
    box["organize"] = not org.strip().lower().startswith("n")
    if investor.strip():
        box["investor"] = investor.strip()
    else:
        box.pop("investor", None)
json.dump(c, open("config.json", "w"), indent=2)
print(f"added '{label}'. Full history is imported on the next 5-minute run.")
PY
.venv/bin/python -c "
import imaplib,sys; from finboard.sources.gmail import secret, KEYCHAIN_SERVICE
M=imaplib.IMAP4_SSL('imap.gmail.com',993,timeout=60); M.login(sys.argv[1], secret(KEYCHAIN_SERVICE, sys.argv[1])); print('login OK'); M.logout()" "$addr"
