# Onboarding: every data source, one at a time

This is the per-source companion to README "Setup". For each source it says what to request, how its file is
protected, what only you (the person) can do, and how to check it worked. It is written for any bank, broker or fund
house: nothing here assumes a particular institution.

**Two rules hold throughout.**

- **Secrets never go through chat.** Passwords, PAN, date of birth and customer IDs go into macOS Keychain (off macOS: a 0600 `.env`, `python -m finboard secret set`) with the
  `security` commands below, typed by you in your own terminal (in Claude Code, prefix the command with `!`). An
  assistant must never ask you to paste one, and you should never paste one into a chat, an issue or a commit.
- **Steps marked USER need you.** Logins, 2FA, macOS permission dialogs and requests on an institution's website are
  yours. An assistant can prepare the command, tell you where to click and verify the result afterwards.

## At a glance

| Source | You do, once | How the file is protected | Picked up from | Check |
|---|---|---|---|---|
| [Gmail](#1-gmail-each-mailbox) | create an app password (USER) | n/a | IMAP, every 5 min | Data health: `mail` job ok |
| [SMS](#2-sms-from-your-iphone) | forwarding + Full Disk Access (USER) | n/a | Messages database | Data health: `sms` job ok |
| [Identity values](#3-identity-values-that-open-statements) | store PAN, name, DOB, IDs in Keychain (USER) | n/a | Keychain | locked PDFs leave `data/failed/` |
| [Mutual fund CAS](#4-mutual-fund-cas-camskfintech) | request it on the registrar's site (USER) | a password **you choose**: use your PAN | Gmail attachment | Authoritative documents: MF registrar statement |
| [Depository CAS](#5-depository-cas-nsdl-or-cdsl) | usually nothing | the rule printed in the mail, typically PAN | Gmail attachment | Holdings reconciliation ✓ |
| [Exchange trade alerts](#6-exchange-trade-alerts-nse-bse) | nothing | the rule printed in the mail, typically PAN in capitals | Gmail attachment | Authoritative documents: Exchange trade alert |
| [Bank account statement](#7-bank-account-statements) | subscribe to monthly e-statements (USER) | varies by bank: the mail states it | Gmail attachment or Downloads | Checks: bank roll-forward |
| [Credit card statement](#8-credit-card-statements) | usually nothing | varies by issuer: the mail states it | Gmail attachment or Downloads | Checks: card billed vs statement |
| [Broker tradebook / order history](#9-broker-tradebooks-and-order-histories) | download from the broker (USER) | none | Downloads | Authoritative documents: Broker tradebook |
| [EPF](#10-epf) | nothing (optional passbook download) | none | SMS; optional PDF | Investments: EPF |
| [NPS](#11-nps) | nothing (optional statement) | the rule printed in the mail, often PRAN-based | SMS; optional PDF | Investments: NPS |
| [PPF, crypto, stock plans](#12-ppf-crypto-exchanges-and-stock-plans) | download the export (USER) | varies | Downloads | the asset appears in Investments |
| [Known balances](#13-known-balances) | state a balance you saw (USER or assistant) | n/a | command or config | the account shows it |

Anything a source sends that no parser understands is kept, masked, under **Data health → Not understood**; see
[When a message is not understood](#when-a-message-is-not-understood).

---

## 1. Gmail (each mailbox)

**What it gives:** bank and card alerts, statements, CAS, exchange and broker mail, fund-house confirmations.

**USER:** turn on 2-Step Verification for the Google account, then create an app password at
[myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords). Then run, in your own terminal:
```sh
scripts/add-mailbox.sh          # asks for the address and the app password; repeat for every mailbox
```
The app password goes straight into Keychain (service `finboard-gmail`). Access is read plus a `Finance` label; mail
is never deleted or sent. A mailbox that receives someone else's investment mail (a parent, a spouse) is added the
same way, with their name at the "Whose investments" prompt (README step 3).

**Check:** the script ends with `login OK`; after the first tick, **Data health → Sync** shows the `mail` job ok. The
first tick reads all past mail and can take 5 to 15 minutes.

## 2. SMS (from your iPhone)

**What it gives:** bank, card, NACH, EPF, NPS and fund-house messages, often the only trace of a transaction.

**USER:**
1. iPhone: Settings → Messages → Text Message Forwarding → turn on this Mac.
2. Mac: System Settings → Privacy & Security → Full Disk Access → `+` → `Cmd-Shift-G` → paste the Python path that
   `scripts/install-services.sh` printed.

Only messages about money are captured (judged by content: an amount or a masked account number plus finance
wording). OTPs and offers are skipped.

**Check:** within 5 minutes **Data health → Sync** shows the `sms` job ok. An assistant's own shell usually lacks Full
Disk Access, so it should verify through the service (`launchctl kickstart -k gui/$(id -u)/com.finboard.tick`), not
by reading the Messages database itself.

## 3. Identity values that open statements

Most Indian statements arrive as password-protected PDFs. finboard builds candidate passwords from values you keep in
Keychain and tries each one; nothing is ever written to disk or shown.

**USER:** each command prompts for the value (nothing is echoed):
```sh
security add-generic-password -s finboard-cas -a pan  -T /usr/bin/security -w    # PAN, in capitals
security add-generic-password -s finboard-cas -a name -T /usr/bin/security -w    # name as printed on statements
security add-generic-password -s finboard-cas -a dob  -T /usr/bin/security -w    # DDMMYYYY
security add-generic-password -s finboard-cas -a pran -T /usr/bin/security -w    # only if you have NPS
# any customer ID, CIF, CRN or client code a statement password needs, one entry each, any name after "id:"
security add-generic-password -s finboard-cas -a id:examplebank_customer -T /usr/bin/security -w
```

**How the password rule is found.** The email that carries a protected PDF states its rule, for example "your PAN in
capitals", "first four letters of your name in capitals followed by your date of birth as DDMM", or "your customer
ID". Built-in templates cover the common rules: `{PAN}`, `{N4}{DDMM}`, `{n4}{DDMM}`, `{DDMMYYYY}`, `{N4}{ID}`, `{ID}`
and more (`DEFAULT_TEMPLATES` in `sources/inbox.py`); `{ID}` is tried with every `id:*` value. For a rule they don't
cover, add a template to `config.json`:
```json
"document_password_templates": ["{N4}{id:examplebank_customer}", "{id:examplebank_customer|last4}{DDMM}"]
```
Fields: `{PAN}` `{pan}` `{N4}` `{n4}` `{Nn4}` (first 4 letters of the name: upper, lower, capitalised) `{DDMM}`
`{DDMMYYYY}` `{YYYY}` `{YY}` `{PRAN}` `{ID}` `{ID4}` `{id:<name>}` `{id:<name>|first4}` `{id:<name>|last4}`.

An assistant can read the rule from the email (the wording, not your values) and write the template; only you store
the values.

**Check:** a PDF that no candidate opens stays in `data/failed/` and is retried automatically on every tick, so once
the missing value or template is in place it moves to `data/processed/` by itself.

## 4. Mutual fund CAS (CAMS+KFintech)

**What it gives:** every mutual fund transaction and unit you hold, whichever app bought it. It is the authority for
mutual funds: it overrides alerts and app mails for the period it covers.

**USER:** on camsonline.com → Investors → Statements → **CAS – CAMS+KFintech**:
- Statement type **Detailed (includes transaction listing)**
- Period **Specific period**, from 01-01-1990 to today (the whole history)
- Folio listing **Transacted and non-transacted** (with zero-balance folios)
- Email: the Gmail you connected
- Password: **you choose it**. Use your PAN in capitals, which finboard already tries.

It arrives within minutes to a day. Request it again any time to re-sync (for example once a quarter).

**Check:** **Data health → Authoritative documents** lists "MF registrar statement" with the dates it covers, and
**Holdings reconciliation** shows ✓ for each fund.

## 5. Depository CAS (NSDL or CDSL)

**What it gives:** stocks, ETFs, bonds, gold bonds and demat mutual funds across all your demat accounts.

**USER, usually nothing:** it is emailed monthly to the address your broker registered. If it doesn't arrive,
register your email in the CAS section of the depository's website (nsdl.co.in or cdslindia.com).

**Password:** the rule is printed in the email; it is typically your PAN. **Check:** Holdings reconciliation ✓ for
each stock and ETF.

## 6. Exchange trade alerts (NSE, BSE)

**What it gives:** every stock trade at exchange prices, whichever broker placed it.

**USER, nothing:** exchanges email these to the address your broker registered. The PDF password rule is in the
mail, typically your PAN in capitals.

**Check:** **Authoritative documents** lists "Exchange trade alert".

## 7. Bank account statements

**What it gives:** cash to the paisa, including the quarter or so of transactions that never produce an alert.

**USER:** in each bank's net banking, find e-statements or statement subscription and choose **monthly, by email**.
For older months, download statements as PDF into `~/Downloads` (or any folder in `watch_folders`); file names
don't matter, content is what's recognised.

**Password:** varies by bank and is stated in the email. Common forms are a customer ID, a date of birth, or name
letters plus date of birth. Store the identifier as `id:<anything>` (step 3); add a template if the combination is
new.

**Check:** **Checks against statements** shows the bank roll-forward passing (opening balance + transactions =
closing balance).

## 8. Credit card statements

**What it gives:** billed amounts, dues and every card line, including ones no alert reported.

**USER, usually nothing:** most issuers email statements by default. If not, turn on e-statements in the card's
net banking.

**Password:** varies by issuer and is stated in the email; name letters plus date of birth is common. **Check:**
**Checks against statements** shows card billed vs statement passing.

## 9. Broker tradebooks and order histories

**What they give:** exact fills between depository statements, and history older than your mailbox.

**USER:** in your broker's reports section, download the tradebook (CSV) or order history (XLSX) for the full period
into `~/Downloads`. No password. Download again whenever you want to fill a gap.

**Check:** **Authoritative documents** lists "Broker tradebook" with its date range.

## 10. EPF

**What it gives:** each month's contribution and the balance per member ID.

**USER, nothing:** EPFO's SMS keep EPF current once SMS is on (step 2). *Optional cross-check:* log in to the EPFO
member passbook portal with your UAN (USER: password and OTP), download each member ID's passbook PDF into
`~/Downloads`.

## 11. NPS

**What it gives:** contributions and a quarterly value.

**USER, nothing:** the CRA's SMS report each contribution. *Optional:* save the CRA transaction statement into
`~/Downloads` for units per scheme. If it is protected, the rule is in the mail and is often PRAN-based (`{PRAN}` is
built in; store `pran` in step 3).

## 12. PPF, crypto exchanges and stock plans

- **PPF:** the bank's PPF statement or passbook PDF into `~/Downloads`.
- **Crypto exchange:** the exchange's full transaction-history CSV into `~/Downloads`.
- **Employer stock plan:** the plan account page saved as PDF into `~/Downloads`.

All are recognised by content. **USER:** each needs your login on that site. If a file is not recognised, it is
ignored (never guessed at); open an issue or ask an assistant to add a parser, describing the file's layout with
synthetic values.

## 13. Known balances

Alert trails have gaps (deleted mail, withdrawals with no message). State a balance you saw in your banking app:
```sh
scripts/set-balance.sh <amount> ["<account label>"]
```
For holdings on a platform (for example "this old exchange account is empty"), record the fact in `config.json`
`confirmed_balances` instead. Either way the ledger is reconciled to it.

---

## What only you can do

1. Create Gmail app passwords and run `scripts/add-mailbox.sh`.
2. Turn on iPhone Text Message Forwarding and grant Full Disk Access.
3. Store PAN, name, date of birth, PRAN and any customer IDs in Keychain (step 3).
4. Request the mutual fund CAS, subscribe to bank e-statements, and download exports from sites that need your login.
5. Decide what is yours: `primary_accounts`, `self_patterns`, family and employer rules in `config.json`.

Everything else (writing templates and rules, checking Data health, adding parsers, re-running the pipeline) an
assistant can do on your machine.

## When a message is not understood

A message from a bank or app that no parser recognises is never dropped. It is kept and listed, grouped by wording,
in **Data health → Not understood**, with personal details masked:

- every digit becomes `9`, so amounts, account numbers, references and dates keep their shape but not their value;
- names after a salutation or a payee word, emails, UPI ids and PANs become `<name>`, `<email>`, `<upi-id>`, `<PAN>`;
- words from your own `config.json` rules (your name, family and payee names) are masked wherever they appear;
- an email sender shows as its domain only.

Click a row to see the masked sample, then **Copy as a parser request**. In a terminal the same list is:
```sh
.venv/bin/python -m finboard unparsed 20
```

**Masking is an aid, not a guarantee.** Read the masked text before you share it anywhere, and remove anything that
still looks personal.

**For an assistant adding a parser** (CLAUDE.md has the full rules):
1. Start from the masked format, never a raw message. Check how common it is (`v_sender_coverage`).
2. Add the parser in `backend/finboard/core/parsers/` (as a wording, not tied to one person's data).
3. Add a synthetic test with made-up values (`XX1234`, `Jane Doe`), plus the same wording from another bank.
4. Run the tests, then re-parse what was already captured: `.venv/bin/python -m finboard replay "<sender>"`.
5. The format disappears from **Not understood** when its messages produce data. A message that carries no money
   data (an OTP, an offer) should be left out by the classifier (`core/mailclass.py`) rather than parsed.
