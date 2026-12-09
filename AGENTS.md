# AGENTS.md: installing finboard with an AI assistant

This file is for an AI assistant (Claude Code, Codex, Cursor, ...) helping someone install finboard on their Mac from a
fresh clone. It is the install runbook. For changing the code, read [CLAUDE.md](CLAUDE.md) instead; for background,
[README.md](README.md).

## Rules for the assistant
- **Never ask for a secret in chat.** Gmail app passwords, PAN, date of birth and statement IDs are typed by the person
  into the dashboard's setup page (preferred) or into a terminal prompt with hidden input. Never echo, log, read back
  (`security ... -w`) or write them to a file.
- Steps marked **USER** need the person: 2FA, app passwords, macOS permission dialogs. Explain what to click, then wait.
- **Don't invent config values.** Leave a key empty rather than guessing an account number, a broker or a name. The app
  shows "Unknown" for what it can't prove; a guessed value silently corrupts totals.
- Don't commit or share anything from `config.json`, `data/`, `logs/` or the Keychain. Don't bypass the pre-commit
  privacy hook (`--no-verify`, `core.hooksPath`).
- Gmail access is read and label only: never delete or send mail.
- Never push to or merge into `main` unless the repo owner explicitly asks in the conversation: push a branch and open a
  pull request. Don't bypass the pre-push guard otherwise.
- Commit messages and PR titles/descriptions follow [CONTRIBUTING.md](CONTRIBUTING.md): a `type(scope): summary`
  subject, a short plain body, trailers last. Squash and merge copies the PR text into the commit.
- Run `.venv/bin/python -m finboard doctor` whenever you're unsure what state the install is in. It is read-only,
  never reads a secret, and prints the fix for every problem. Exit status 1 means at least one FAIL.
- Before anything that rewrites the ledger on an existing install (`python -m finboard rebuild`, an upgrade), back up
  the database: `.venv/bin/python -m finboard backup --label pre-rebuild`. Never `cp` a live database: it is in WAL
  mode, and a copied file without its `-wal` misses recent writes (and copying one back over it corrupts it).

## 0. Prerequisites (macOS 13+)
```sh
xcode-select -p >/dev/null || xcode-select --install     # USER: accept the dialog (git, compilers)
command -v brew || echo "install Homebrew from https://brew.sh"   # USER: needs their password
brew install uv node
node --version && uv --version                            # both must print a version
```
If `node --version` prints a `dyld: Library not loaded` error, Homebrew's Node is broken: `brew update && brew upgrade
&& brew reinstall node`, or install Node 22 with nvm/fnm (`frontend/.nvmrc`). Vite needs Node 20.19+.

**One command for steps 1 and 2:** `scripts/install.sh` (after `git clone`) runs the prerequisite checks, step 1,
step 2 and `finboard doctor`, then opens the setup page (step 3). It stops with the fix if a prerequisite is missing,
and it refuses to move services that already run another checkout (`--force` to do it on purpose, `--no-services` to
leave them alone). On an existing database it backs up (`pre-install`) and runs `upgrade-check` first. Use the steps
below to see or redo one part, and use them to check its result.

## 1. Clone and install
```sh
git clone <repo-url> finboard && cd finboard
scripts/setup.sh
```
Creates `.venv` (Python 3.12 via uv, from `.python-version`), installs the backend's pinned packages
(`backend/requirements.lock`), builds the dashboard UI into `frontend/dist`, creates
`data/` and `logs/`, copies `config.example.json` to `config.json`, installs the privacy pre-commit hook, and ends with
`finboard doctor`. It exits non-zero if the UI couldn't be built.

**Verify:** doctor shows no `FAIL` for python, python packages, node, dashboard UI and config.json. Warnings about Gmail,
identity, SMS, database and services are expected at this point. Optional: `.venv/bin/python -m pytest backend -q`.

## 2. Start the services
```sh
scripts/install-services.sh
```
Creates the empty database if needed and installs four launchd agents: `com.finboard.server` (dashboard + API),
`com.finboard.watch` (new SMS and mail within seconds), `com.finboard.tick` (every 5 minutes) and
`com.finboard.nightly` (02:30). It prints the Python path that needs Full Disk Access for SMS (step 3).

**Verify:** `curl -s http://127.0.0.1:8765/api/health` prints `{"ok": true}`.

## 3. The setup page (USER, in the browser)
Open **http://127.0.0.1:8765**. On a fresh install it opens the setup page, which walks the person through:

| Step | What the person does | Needed? |
|---|---|---|
| Gmail | Create an app password at https://myaccount.google.com/apppasswords (needs 2-Step Verification on), paste it into the page with the address. The page tests the login, then stores it in the Keychain (off macOS: the 0600 `.env`, see README step 3). Add more mailboxes (e.g. a family member whose investments count) the same way. | yes |
| Identity | PAN, name as on statements, date of birth (PRAN optional). Used only to open password-protected statements; stored in the Keychain (off macOS: the 0600 `.env`). | yes |
| SMS | On the iPhone: Settings → Messages → Text Message Forwarding → this Mac. On the Mac: System Settings → Privacy & Security → Full Disk Access → `+` → `Cmd-Shift-G` → paste the Python path from step 2. | optional, recommended |
| Profile | How their name appears as a payee, employer (for salary), family accounts, FIRE target. | optional |
| Statements | Request the CAS and e-statements listed on the page (one-time, see README step 7). | optional, recommended |
| First sync | Start it on the page. The first run reads all past finance mail: 5-15 minutes. | yes |

You can follow progress without the browser: `curl -s http://127.0.0.1:8765/api/setup` returns every step's `done`
flag and `sync.state` / `sync.progress` (never secret values, only whether they are present).

Terminal fallbacks, if the page can't be used: `scripts/add-mailbox.sh` (Gmail, hidden input) and README step 3
(`security add-generic-password ... -w` prompts for the value).

## 4. Check the result
```sh
.venv/bin/python -m finboard doctor        # expect READY, or only the SMS warning if SMS was skipped
.venv/bin/python -m finboard verify        # data checks against statements; failures are listed on the Health page
```
Then look at the dashboard with the person. Numbers should match their bank app and latest statements; anything that
doesn't is a gap in the data (a missing statement or an unrecognised message), not something to patch in config.
The Health page lists unrecognised messages and missing documents.

## Upgrading an existing install
Stop the services first: they run the checkout's code directly (an editable install), so after `git pull` the next
5-minute tick would already run new code against the database.
```sh
scripts/uninstall-services.sh                              # stops all four services; data/ and config.json are untouched
.venv/bin/python -m finboard backup --label pre-upgrade    # prints the backup's path: keep it for a rollback
PREV=$(git rev-parse HEAD)                                 # the commit to go back to
git pull --ff-only
scripts/setup.sh                                           # new dependencies, rebuilt UI, doctor
.venv/bin/python -m finboard upgrade-check --resolve       # the new code on a COPY of the database: must print UPGRADE OK
scripts/install-services.sh                                # starts the services; they upgrade the real database
.venv/bin/python -m finboard doctor
```
An install older than the `backup` command backs up with
`sqlite3 data/finboard.db ".backup data/backups/finboard-pre-upgrade-$(date +%Y%m%d).db"` instead.

**What upgrade-check does.** It copies the database (SQLite's backup API, so the copy is consistent), opens the copy with
the new code, which applies the schema change exactly as the services will, and checks: the upgrade committed, every
column the schema declares exists, `integrity_check` and `foreign_key_check` pass, and no source, account, instrument,
category or price row was lost. `--resolve` also rebuilds the ledger on the copy with the new code and prints the ledger
row counts before and after and the `verify` checks. The verify lines are information: `networth_jumps`,
`cas_pre_correction` and `card_cycle_identity` often fail on real data (see `gate`). Only the `problem` lines and
`UPGRADE FAILED` block an upgrade. The real database is only read. Exit status 1 on failure.

A schema upgrade itself is one transaction: if it fails (for example a column the code needs can't be added), it rolls
back and the database keeps its old schema, and every job refuses to start until the code is fixed.

**If upgrade-check fails**, go back to the previous code and restart the services on it; report the `problem` lines:
```sh
git reset --keep "$PREV" && scripts/setup.sh && scripts/install-services.sh
```
**If the numbers look wrong after an upgrade**, put the backup back (the current database is backed up first, as
`...-pre-restore.db`), then go back to the previous code as above:
```sh
scripts/uninstall-services.sh
.venv/bin/python -m finboard restore data/backups/<the pre-upgrade file>.db
```
`backup --keep N` deletes all but the newest N backups that the command made (named `finboard-YYYYmmdd-HHMMSS*.db`);
backups named any other way are never touched.

## Troubleshooting
| Symptom | Fix |
|---|---|
| doctor: `node ... does not start` | Homebrew's Node is broken: `brew reinstall node`, or use nvm/fnm. Then re-run `scripts/setup.sh`. |
| Dashboard says "UI not built" | `cd frontend && npm ci && npm run build` |
| doctor: `gmail password ... no app password` | The person re-enters it on the setup page or with `scripts/add-mailbox.sh`. |
| doctor: `sms access` warning | Expected in a terminal without Full Disk Access. The setup page's SMS step checks the service's own access. |
| A PDF stays in `data/failed/` | Its password needs a value that isn't stored yet (the email usually states the rule). Add it on the setup page or as `id:<name>` (README step 3); it is retried automatically. |
| `server` not reachable | `scripts/install-services.sh`, then `logs/server.log`. |

## Uninstall
`scripts/uninstall-services.sh`, then delete the folder. Keychain items: `security delete-generic-password -s
finboard-gmail -a <address>` and `-s finboard-cas -a <pan|name|dob|...>`.
