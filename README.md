# finboard

A **local, private personal-finance dashboard** for Indian investors. It tracks net worth, investments and cash flow,
and updates itself every 5 minutes from data you already receive:

- **Gmail**: bank/card alerts, card and bank statements, consolidated statements (CAS), broker and fund-house mails
- **SMS** (Messages app on a Mac linked to your iPhone): bank, card, NACH, NPS and fund-house messages
- **Statements and exports**: bank account statements, card statements, CDSL/NSDL/CAMS CAS, Zerodha tradebook CSVs
- **Free price feeds**: AMFI NAVs, NSE/US stocks (Yahoo), crypto (CoinGecko), gold (IBJA), NPS (npsnav.in)

Everything runs on your Mac. Your data stays in `data/` and secrets stay in macOS Keychain. Nothing is sent anywhere
except read-only requests to public price APIs and IMAP access to your own Gmail.


---

## For Claude / automated setup

An AI assistant installing finboard should follow **[AGENTS.md](AGENTS.md)**: the install runbook, with a check after
every step and the rules for secrets. `.venv/bin/python -m finboard doctor` tells you at any point what is missing and
how to fix it. Steps marked **USER** need a human (passwords, 2FA, macOS permission dialogs); never ask them to paste
a secret into chat.

**Quick path:** `scripts/install.sh`. It checks the prerequisites, runs `scripts/setup.sh` and
`scripts/install-services.sh`, runs `finboard doctor` and opens http://127.0.0.1:8765: on a fresh install the dashboard
opens its setup page (Gmail, identity, SMS, profile, statements, first sync). It is safe to re-run; on an existing
database it backs up and runs `upgrade-check` before restarting the services. `--no-services` sets up a checkout without
touching launchd (CI, a second clone). The steps below are the same thing done by hand.

---

## Requirements

| Requirement | Why | Required? |
|---|---|---|
| macOS 13+ | launchd services, Keychain, Messages database | yes |
| Python 3.11+ (installed by `uv`) | backend | yes |
| [uv](https://docs.astral.sh/uv/) (`brew install uv`) | creates the venv and fetches Python | recommended |
| Node 20.19+ (22 recommended) | builds the dashboard UI (`frontend/`, React + Vite 7) | yes |
| A Chromium browser (Brave/Chrome) | optional browser automation and UI screenshots | optional |
| `sqlite3` CLI (preinstalled on macOS) | inspecting the database by hand | yes |

## Access you will grant

| Access | What it enables | How | Stored where |
|---|---|---|---|
| **Gmail app password** (per mailbox) | read-only IMAP sync plus applying a `Finance` label | Google Account → Security → 2-Step Verification on → [App passwords](https://myaccount.google.com/apppasswords) | Keychain `finboard-gmail` |
| **Full Disk Access** for the venv's Python | reading SMS from `~/Library/Messages/chat.db` (read-only) | System Settings → Privacy & Security → Full Disk Access | macOS |
| **PAN** | opens CAS, NSE, KFintech and many bank PDFs | Keychain (below) | Keychain `finboard-cas` / `pan` |
| **Name + date of birth** | card and bank statement passwords (e.g. `NAME` first 4 letters + `DDMM`) | Keychain | `finboard-cas` / `name`, `dob` |
| **PRAN** (optional) | NPS documents | Keychain | `finboard-cas` / `pran` |
| **Other identifiers** (optional, any bank or broker) | statements whose password uses a customer ID, CIF, CRN, client ID, etc. | Keychain, one entry per identifier, named `id:<anything>` | `finboard-cas` / `id:<name>` |

Gmail access is **read** plus **labels/archive only**: the organiser adds a `Finance` label and archives money mail
out of the inbox. It never deletes or sends mail.

---

## Setup

### 1. Clone and install
```sh
git clone <your-fork-url> finboard && cd finboard
scripts/setup.sh
```
Creates `.venv` (Python from `.python-version`), installs the backend's pinned packages from `backend/requirements.lock`
(then `pip install --no-deps -e backend`), installs and **builds** the dashboard UI
(`frontend/dist`), installs automation deps, creates `data/` and `logs/`, copies `config.example.json` → `config.json`,
and installs the privacy pre-commit hook. Takes about a minute on a fresh machine. No data is seeded: everything below
comes from your own mail, SMS and statements.

*Verify:* the `finboard doctor` report at the end shows no `FAIL` (warnings about Gmail, identity, SMS and services are
expected until the next steps). Optional: `.venv/bin/python -m pytest backend -q` → all tests pass.

*Try it first (optional):* `.venv/bin/python -m finboard demo --serve` builds a fictional person's 14 months of money
in `data/demo/` (its own `config.json` and database; yours are never touched) and serves it at http://127.0.0.1:8765
with a "Demo database" banner. The data goes through the real parsers and pipeline and needs no network. Stop it with
Ctrl-C and carry on with step 2; delete `data/demo/` when you no longer want it. To serve it next to the real
dashboard, set another port: `FIN_PORT=8766 .venv/bin/python -m finboard demo --serve`.

### 2. Edit `config.json` (or use the setup page)
Minimum: `gmail.user` (your Gmail address) and `primary_accounts` (bank label → last 4 digits of your savings account;
labels: `HDFC`, `ICICI`, `SBI`, `Axis`, `Kotak`, `IDFC First`, `Yes`, `IndusInd`, ... see `BANKS` in `core/parsers/institutions.py`).
Optional: `self_patterns` (how your name appears as a payee), `category_rules` (employer name → Salary, family
names, etc.), `target_allocation`, `monthly_budget`. Every key is explained inline in `config.example.json`.

*Verify:* `.venv/bin/python -c "import json; json.load(open('config.json'))"` prints nothing.

### 3. Store secrets in Keychain (**USER**)
Each command prompts for the value; nothing is echoed or written to disk.
```sh
scripts/add-mailbox.sh                                                           # Gmail address + app password; repeat per mailbox
security add-generic-password -s finboard-cas -a pan  -T /usr/bin/security -w    # PAN, upper case
security add-generic-password -s finboard-cas -a name -T /usr/bin/security -w    # name as on statements, e.g. FIRST LAST
security add-generic-password -s finboard-cas -a dob  -T /usr/bin/security -w    # DDMMYYYY
security add-generic-password -s finboard-cas -a pran -T /usr/bin/security -w    # optional
# optional, any number, any bank/broker: a customer ID / CIF / CRN a statement password needs
security add-generic-password -s finboard-cas -a id:hdfc_customer -T /usr/bin/security -w
```
**Not on a Mac, or developing without the Keychain?** Secrets then come from environment variables or a git-ignored
`.env` in the repo (it must be `chmod 600`, or it is ignored). `FINBOARD_SECRETS=keychain|file` picks the backend
(default: Keychain on macOS, file elsewhere). Store values without echoing them:
```sh
.venv/bin/python -m finboard secret set gmail jane.doe@example.com    # app password, input hidden
.venv/bin/python -m finboard secret set cas pan                       # also name, dob, pran, id:<anything>
.venv/bin/python -m finboard secret list                              # names only, never values
```
Each becomes a line like `FINBOARD_CAS__PAN=...` (`FINBOARD_<service>__<account>`, upper case, other characters
`_`); an environment variable of the same name wins. Details: `backend/finboard/core/secrets.py`.
**How statement passwords work (any bank):** the emails that carry protected PDFs state their rule, such as "first
4 letters of your name in capitals + date of birth (DDMM)" or "your customer ID". finboard builds candidates from
built-in templates covering the common Indian rules (`{PAN}`, `{N4}{DDMM}`, `{n4}{DDMM}`, `{DDMMYYYY}`,
`{N4}{ID}`, `{ID}`, ...), where `{ID}` is tried with every `id:*` value you stored. For a rule the defaults
don't cover, add a template to `config.json`:
```json
"document_password_templates": ["{N4}{id:hdfc_customer}", "{PAN}{YYYY}"]
```
Fields: `{PAN}` `{pan}` `{N4}`/`{n4}`/`{Nn4}` (first 4 letters of name: upper/lower/capitalised) `{DDMM}`
`{DDMMYYYY}` `{YYYY}` `{YY}` `{PRAN}` `{ID}` `{ID4}` (last 4 of an ID) and `{id:<name>}`. A PDF that no candidate
opens stays in `data/failed/` and is retried automatically after you add the missing value.
*Verify:* `scripts/add-mailbox.sh` ends with `login OK`.

**Another person's investments (optional).** If a family member's investment mail arrives in their own Gmail, add
that mailbox with `scripts/add-mailbox.sh` and give their name at the "Whose investments" prompt. Their holdings then
live in their own accounts (`Groww (Name)`), and their CAS or depository statement corrects only their holdings,
never yours, even when you both hold the same fund. To open their statements, store their identifiers as extra
Keychain values (`security add-generic-password -s finboard-cas -a id:<name>_pan -T /usr/bin/security -w`); every
`id:` value is tried as a password. Their bank account (seen in that mailbox) counts in your cash only if you want it
to: mark it `"family"` in `accounts.owners` to keep it out.

### 4. (Optional) Add older statements and exports
History builds only from your email, SMS and statements; there is no hand-kept trade log. For years your mailbox no
longer has, drop the platform's own exports into `data/inbox` (or any watch folder): broker tradebooks (CSV), order
histories (XLSX), a crypto exchange's transaction-history CSV, a stock-plan account page (PDF), CAS and depository
statements. Then:
```sh
.venv/bin/python -m finboard inbox && .venv/bin/python -m finboard resolve
.venv/bin/python -m finboard history          # backfill price history for the net-worth chart (2-5 min)
```

### 5. Start the services
```sh
scripts/install-services.sh
```
Installs four launchd agents, all on the same database (`data/finboard.db`, or `--db PATH`): `com.finboard.server`
(dashboard and API, always on), `com.finboard.watch` (new SMS within seconds, new mail within ~30 s), `com.finboard.tick`
(every 5 minutes, the fallback) and `com.finboard.nightly` (02:30). The first tick reads **all** past matching mail, which
can take 5-15 minutes.

*Verify:* `curl -s http://127.0.0.1:8765/api/health` → `{"ok": true}`, then open **http://127.0.0.1:8765**.

### 6. Enable SMS (**USER**, optional but recommended)
1. On your iPhone: Settings → Messages → Text Message Forwarding → enable this Mac.
2. Grant **Full Disk Access** to the path printed by `install-services.sh` (System Settings → Privacy & Security →
   Full Disk Access → `+` → `Cmd-Shift-G` → paste the path).

*Verify:* within 5 minutes **Data health** shows an `sms` job with `scanned > 0`.

### 7. One-time document setup (**USER**, about 15 minutes, any bank or broker)
Alerts are a convenience, not a record: about a quarter of real bank transactions never produce an SMS or email,
and broker emails differ per app. The ledger is built from **official statements that are the same whichever app,
broker or bank you use**. Arrange these once; afterwards they arrive by email and are picked up automatically.
Use your **PAN in capitals** as the password wherever a form asks you to set one, so finboard can open the PDF.

| # | Document | What it makes exact | How (once) |
|---|---|---|---|
| 1 | **Mutual fund CAS, CAMS + KFintech, "Detailed", since 1990** | Every mutual fund transaction and unit, whichever app bought it (Groww, Zerodha Coin, Kuvera, INDmoney, direct) | camsonline.com → Investors → Statements → CAS – CAMS+KFintech. Statement type **Detailed (includes transaction listing)**, period **Specific: 01-01-1990 to today**, folio listing **Transacted and non-transacted (with zero-balance folios)**, email = the Gmail you connected, password = PAN. Arrives in minutes to a day. Repeat any time to re-sync. |
| 2 | **Depository CAS (NSDL or CDSL)** | Stocks, ETFs, bonds, SGBs and demat mutual funds across all your demat accounts | Sent monthly by default to the email registered with your broker. If you don't get it, register your email at cdslindia.com or nsdl.co.in (CAS section). |
| 3 | **Exchange trade alerts (NSE/BSE)** | Every stock trade with exchange prices, any broker | On by default (SEBI rule) for the email your broker registered. Nothing to do. |
| 4 | **Bank account e-statement, monthly by email** | Cash, to the paisa | In each bank's net banking: e-statements / statement subscription → monthly, by email. |
| 5 | **Credit card statements by email** | Billed amounts, dues | Usually on by default. |
| 6 | **EPF** (salaried) | Every PF contribution and balance | Nothing to do: EPFO's SMS (balance per member ID + each month's contribution) and yearly interest SMS keep EPF current. *Optional cross-check:* passbook.epfindia.gov.in → each member ID → download the passbook into `~/Downloads`. |
| 7 | **NPS** (if you have NPS) | NPS contributions and value | Nothing to do: the CRA's SMS report each contribution and a quarterly investment value. *Optional:* drop the CRA transaction statement into `~/Downloads` for units per scheme. |
| 8 | *Optional:* broker tradebook CSV | Exact fills between statements | e.g. Zerodha Console → Reports → Tradebook → CSV into `~/Downloads`. |

Per-source detail (what to request, password rules, what only you can do): [docs/ONBOARDING.md](docs/ONBOARDING.md).
Documents downloaded to `~/Downloads` (or `watch_folders`) are recognised by content within 5 minutes; file names
don't matter and nothing needs renaming. *Verify:* **Data health → Authoritative documents** lists each statement with
the date range it governs, and **Holdings reconciliation** shows ✓ for every holding.

If you kept a trade spreadsheet (step 4), it is only a starting point: the statements above override it for every
period they cover.

---

### Dashboard UI (build and development)
The UI lives in `frontend/` (React, TypeScript, Vite, Framer Motion; design brief in [docs/DESIGN.md](docs/DESIGN.md)).
`scripts/setup.sh` builds it into `frontend/dist`, which the server serves. Rebuild after UI changes:
```sh
cd frontend && npm ci && npm run build      # typecheck + tests + bundle + guard; writes frontend/dist
npm test                                    # unit tests only
npm run validate:mock                       # demo data vs the backend's response schemas (docs/API.md)
```
To try a build without replacing the served one, build elsewhere and preview it:
`npx vite build --outDir /tmp/finboard-ui && npx vite preview --outDir /tmp/finboard-ui --port 8797`.
For UI development, run the dev server with hot reload; it proxies `/api` to the running server on 8765:
```sh
cd frontend && npm run dev                  # http://127.0.0.1:5173  (FINBOARD_API=http://127.0.0.1:<port> to proxy elsewhere)
```
Data source: the UI reads data only through `frontend/src/api/` (`source.ts`). Production builds always read the
backend. `?data=mock` (or the dev server) shows a synthetic demo portfolio with a persistent "Demo data" banner, handy
for screenshots without personal data. Fonts are self-hosted; the UI makes no external requests.

## Coverage (any bank, any broker)
| Source | How it's recognised | If your institution's wording is new |
|---|---|---|
| Bank and card alerts (SMS and email) | sender (DLT header or domain) for 20+ banks, then generic Indian wordings ("debited/credited/spent/sent INR …, A/c XX1234") | it lands in **Data health → Not understood**, never silently dropped; add a parser plus a synthetic test |
| Unknown SMS senders | any business sender writing about money is routed by the bank named in the text | same |
| Statements, CAS, passbooks, tradebooks | file **content**, from Gmail or any watch folder | unrecognised files are ignored; tax documents are skipped |
| Brokers / platforms | read from the document (trade confirmation, contract note, depository participant, the bank sending a PPF statement); otherwise **Unknown** until a later document says | add a parser for that document; config cannot name a platform |

Your own facts are config, not code: which accounts are yours (`primary_accounts`, `self_patterns`), family and
employer names (`category_rules`), an account you invest *from* (a rule with kind `investment`, so transfers
count as saved, not spent), and known balances (`confirmed_balances`).

## Daily use
- Dashboard: http://127.0.0.1:8765 (Overview, Investments, Cash flow, Accounts, Activity; Data health from the sync pill)
- **Data health** (`/health`): job health, emails/SMS no parser understood, holdings vs depository statement
- Keyboard: `1`-`5` switch pages, `6` data health, `/` search activity, `t` theme, `Esc` closes a detail panel
- Manual run: `.venv/bin/python -m finboard tick` (run `python -m finboard` for every job: capture, `resolve`, `rebuild`,
  `replay`, `reparse`, `verify`, `gate`, `balance`, ...)
- After a parser fix, re-run it over already-captured mail (no download): `.venv/bin/python -m finboard reparse "from:example-exchange.com"`,
  or everything with `.venv/bin/python -m finboard replay`
- Email trails can be incomplete (deleted mails, withdrawals with no email). State known facts in `config.json`
  `confirmed_balances` (e.g. "this old exchange account is empty") and the ledger is reconciled to them.
- Logs: `logs/*.log`
- Backup: `.venv/bin/python -m finboard backup` writes one self-contained copy to `data/backups/` (safe while the
  services run). `restore <file>` puts one back.
- Upgrade: follow [AGENTS.md, Upgrading](AGENTS.md#upgrading-an-existing-install): stop the services, back up, `git pull`,
  `scripts/setup.sh`, `python -m finboard upgrade-check --resolve` (the new code on a copy of your database), then
  `scripts/install-services.sh`.

## Troubleshooting
| Symptom | Fix |
|---|---|
| anything | `.venv/bin/python -m finboard doctor` checks the whole install and prints a fix for each problem |
| `mail -> skipped: ...` | set `gmail.user` in config.json and run `scripts/add-mailbox.sh` |
| `sms -> no access` | Full Disk Access is missing for the exact path printed by `install-services.sh` |
| a PDF stays in `data/failed/` | its password isn't derivable from Keychain; the email body usually says the rule. Add the missing value (step 3) |
| cash looks wrong | load a bank statement, or `scripts/set-balance.sh <amount>` |
| a fund's units look wrong | save a Zerodha tradebook CSV to Downloads, or forward a CAS to your Gmail |
| dashboard down | `scripts/install-services.sh` (re-run is safe); check `logs/server.log` |

## Uninstall
`scripts/uninstall-services.sh` removes the services. Delete the folder to remove all data. Remove the Keychain
entries with `security delete-generic-password -s finboard-gmail -a <email>` (and `finboard-cas`).

## Project layout
```
backend/finboard/
  store/       the database (docs/SCHEMA.md): schema, capture, documents, resolve (cash, trades, cards, links), jobs
  core/        config, lock, mail classification, parsers/ (wording per area; text in, records out)
  sources/     gmail, sms, organize (Gmail labels), intake + inbox (documents), statements/tradebook/epf/order_history/
               crypto_ledger (document parsers), prices (public price feeds)
  analytics/   read-only views of the ledger: portfolio (FIFO, XIRR, tax), cash flow, recurring, goals, verify
  api/         Flask JSON API (docs/API.md); also serves frontend/dist
  watch.py     real-time watcher; python -m finboard <job> is the single entry point
backend/tests/ parser tests on synthetic samples
frontend/      dashboard UI: React + TypeScript + Vite (src/views, components, charts, api); built to frontend/dist
automation/    Playwright runner driving your Chromium browser (login once, run tasks headless)
deploy/        launchd templates      scripts/   setup, services, mailbox, balance, privacy check
docs/          architecture and data-source notes
```
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how sources are merged and which source wins.

## Privacy
- `config.json`, `data/`, `logs/`, `automation/profile/` and `.private-patterns` are git-ignored.
- The pre-commit hook (`scripts/check-private-data.sh`) blocks commits containing personal files, PAN-shaped
  strings, personal email addresses, or anything listed in your local `.private-patterns`.
- The API binds to `127.0.0.1` only.

## Contributing
New bank or broker formats are the most valuable contribution. Add a parser in `backend/finboard/core/parsers/` (banking, investing, institutions)
plus a **synthetic** sample in `backend/tests/test_parsers.py` (never real messages), and run
`.venv/bin/python -m pytest backend`. See [CLAUDE.md](CLAUDE.md) for conventions.

Dependencies are pinned: Python in `backend/requirements.lock` (exact versions with hashes, from
`backend/pyproject.toml`), Node in each `package-lock.json` (exact versions in `package.json`, `npm ci` installs). To add
or upgrade a Python package, edit `backend/pyproject.toml`, run `scripts/lock-deps.sh` (`--upgrade` to move everything
to its newest allowed version), re-run `scripts/setup.sh`, and commit the lock. CI fails if the lock is out of date.

## License
MIT. See [LICENSE](LICENSE). This is not financial advice; tax figures are estimates.
