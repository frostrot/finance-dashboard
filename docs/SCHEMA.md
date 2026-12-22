# Storage schema: sources, facts, ledger, links

Status: **live.** The DDL, views and pipeline are in `backend/finboard/store/` (`schema.py` is the source of truth for
every table and view below; `PRAGMA user_version` = 3, and `schema_meta` holds a fingerprint of the DDL, so a changed
schema upgrades once on the next connect). Entry point: `python -m finboard <job>`. Database: `data/finboard.db`, or
`FINBOARD_DB`.

## 1. Principles

1. **Three layers, one direction.** Sources are immutable and never deleted by a rebuild. Facts record what each
   source says and are rebuilt by replaying the sources through today's parsers. The ledger has one row per real event
   and is recomputed by `resolve()`. `python -m finboard rebuild` re-creates the facts, then resolves.
2. **Integer keys and foreign keys everywhere.** Fact and ledger rows hold ids, not free-text account, merchant or
   asset strings. The raw text from a source is kept once, next to the resolved id (`merchant_raw`, `description`).
3. **Money is exact.** Every rupee amount is an INTEGER in paise, in `*_p` columns, in tables and in views alike.
   Analytics sums integers and converts to rupees once, at the API boundary. Units and per-unit prices are REAL.
4. **Stable ledger identity.** `txn.uid` and `trade.uid` are hashes of the row's strongest key, and `id` is the same
   hash as a 52-bit integer, which is safe in JavaScript. A resolve or a rebuild never changes the id of a row whose
   key is unchanged. Links, provenance, URLs and API ids use them.
5. **Provenance is rows, not strings.** `txn_source` and `trade_source` point at one row of the unified `source`
   table: a message, a document line, a manual entry, a txn or a config rule. Each pointer has a role.
6. **Relationships are rows.** `link` records card settlements, own and family transfers, investment funding,
   redemption payouts and refunds. With it, one query follows a rupee from a bank debit to the units it bought.
7. **Dimensions are keyed on the strongest identifier.** Accounts use `account.key`. Instruments use the ISIN when
   known; a name is only an alias. People are keyed by their UPI handle, so two people with the same name stay
   distinct. Categories are unique on (parent, name). Ids survive rebuilds.
8. **One transaction per resolve, upserted by uid.** Resolve runs as `BEGIN IMMEDIATE … COMMIT`, with a SAVEPOINT
   per step. It builds the new ledger in TEMP tables that shadow the real ones, then upserts by uid (`store/sync.py`):
   vanished rows are deleted, changed rows are updated in place, and unchanged rows are untouched. A resolve with no
   new input writes nothing and leaves `state.ledger_version` unchanged. `state.ledger_changed_since` gives the
   earliest changed date, for incremental `networth_daily`. With WAL, readers see the whole old ledger or the whole
   new one.
9. **One owner per metric.** The schema owns facts, links, `kind`, the category tree and coverage counts. Analytics
   owns valuation and statistics: FIFO, XIRR, the net-worth series and recurring streams. It writes them into the
   derived tables defined here (`networth_daily`, `recurring_stream`), through `analytics.materialize.run(con)`.
   Resolve calls `materialize.run(con)` inside its own transaction.

## 2. ERD

```mermaid
erDiagram
    institution ||--o{ account : has
    account ||--o{ account_alias : "known as"
    account ||--o{ txn : posts
    account ||--o{ trade : "platform of"
    account ||--o{ balance : anchors
    account ||--o{ card_cycle : statements
    instrument ||--o{ instrument_alias : "isin / name"
    instrument ||--o{ trade : ""
    instrument ||--o{ price : ""
    instrument ||--o{ valuation : ""
    instrument ||--o{ holding_snapshot : ""
    category ||--o{ category : "group of"
    category ||--o{ txn : ""
    merchant ||--o{ merchant_alias : ""
    merchant ||--o{ txn : ""
    source }o--|| raw_message : "raw:"
    source }o--|| document : "doc:"
    source }o--|| manual_entry : "manual:"
    txn ||--o{ txn_source : provenance
    trade ||--o{ trade_source : provenance
    source ||--o{ txn_source : ""
    source ||--o{ trade_source : ""
    raw_message ||--o{ txn_fact : ""
    document ||--o{ txn_fact : ""
    txn ||--o{ link : "txn / other_txn"
    trade ||--o{ link : "trade"
    recurring_stream ||--o{ recurring_member : ""
```

## 3. Tables

Legend: **S** = source of truth, kept by rebuild. **D** = dimension, kept and upserted. **F** = fact, rebuilt by
replay. **L** = ledger, recomputed by resolve. **A** = analytics-derived (defined here, written by analytics).
**C** = cache, re-fetchable.

### 3.1 Sources (S)
| table | key columns | notes |
|---|---|---|
| `raw_message` | `id`, `ref` UNIQUE (opaque: email Message-ID, `sms:<Messages guid>`, older `sms:<rowid>`), `channel`, `mailbox`, `received` (19-char CHECK), `sender`, `subject`, `body`, `captured` | Every email and SMS, stored once and never changed. A compatibility view `raw_messages` serves the capture modules. |
| `document` | `id`, `doc_key` UNIQUE, `kind` (CHECK list), `file_name`, `sha1`, `received`, `sender`, `subject`, `account_id`, `platform`, `date_from`, `date_to`, `payload` JSON, `added` | One row per parsed statement, CAS, tradebook, order history, crypto ledger or passbook. `payload` holds the parsed rows, so a rebuild needs no PDF and no password (shapes are listed in `store/documents.py`). |
| `manual_entry` | `id`, `kind` (balance/trade/valuation), `account_id`, `instrument_id`, `as_of`, `amount_p`, `units`, `note` | Facts only the user knows. |
| `state` | `k`, `v` | Sync cursors, plus `ledger_version` and `ledger_resolved_at`. |
| `runs` | `id`, `job`, `started`, `finished`, `ok`, `detail` | Job log. |
| `snapshot` | `date`, `json` | The valuation as seen that day. It cannot be reproduced later, so it is kept. |

`config.json` is also a source. Resolve re-applies it every run: `accounts.names`, `accounts.owners`, `household`,
`category_rules`, `self_patterns`, `merchant_aliases`, `analytics.spend_groups`, `analytics.income_groups`,
`analytics.essential_groups`, `confirmed_balances` and `bank_investments`. Config never states where a holding is
kept: a trade's platform comes from its document or the depository statement, otherwise it is unknown (`platforms`
and `default_platform` are retired; `finboard doctor` warns when they are set).

### 3.2 Dimensions (D)
| table | columns | identity |
|---|---|---|
| `institution` | `id`, `name`, `kind` | UNIQUE(name) |
| `account` | `id`, `key`, `institution_id`, `type` (bank card wallet demat broker mf_platform epf nps ppf crypto p2p loan other), `name`, `last4`, `owner` (self/family), `status` (confirmed/unconfirmed), `included`, `currency`, `opened`, `closed`, `investor` (NULL = the user; another person's name from config `gmail.accounts[].investor`) | UNIQUE(key) = type : canonical institution slug : last4, e.g. `bank:hdfc:1234`, `card:icici:5678`, `platform:example broker`. An account is confirmed by config (`accounts.confirmed`, `owners`, `names`, `primary_accounts`), by statement evidence (a document, card notice, or statement/manual balance), or by ≥3 alert messages over ≥2 months with a known last4. Otherwise it is `unconfirmed`, excluded from totals (`included = 0`) and listed in `v_accounts`. Owners match the full key, an alias or the name, never a bare last4. |
| `account_alias` | `alias` PK, `account_id` | Every label a parser or config has used. Labels that config `accounts.names` maps to one display name are one account. |
| `institution_alias` | `alias` PK (canonical slug, e.g. `idfc first`), `institution_id` | One institution however a parser spells it (N4). |
| `instrument` | `id`, `key`, `name`, `asset_class`, `sub_class`, `isin`, `amfi_code`, `symbol`, `provider`, `currency`, `liquid` | UNIQUE(key), UNIQUE(isin) WHERE isin is set; key = ISIN, else `amfi:<code>`, else `<class>:<name>` |
| `instrument_alias` | `alias` PK, `instrument_id`, `kind` (isin/amfi/symbol/name) | Names resolve only through this table. |
| `category` | `id`, `name`, `parent_id` (NULL = group), `kind`, `essential` (on groups), `sort` | UNIQUE(COALESCE(parent_id,0), name) |
| `merchant` | `id`, `key`, `name`, `kind` (merchant person self employer institution), `category_id`, `vpa` | UNIQUE(key): `vpa:<handle>`, else `name:<normalised name>`; a config `merchant_aliases` name wins |
| `merchant_alias` | `alias` PK, `merchant_id` | Normalised raw spellings. |
| `source` | `id`, `key`, `kind` (raw_message document manual_entry txn config), `raw_message_id`, `document_id`, `line`, `manual_entry_id`, `txn_uid`, `rule` | UNIQUE(key): `raw:<ref>`, `doc:<doc_key>#<line>`, `manual:<id>`, `txn:<uid>`, `config:<rule>` |

### 3.3 Facts (F), rebuilt by replay
| table | columns | from |
|---|---|---|
| `txn_fact` | `id`, `raw_message_id` XOR `document_id`, `line`, `source` (sms email card_statement bank_statement), `account_id`, `ts`, `direction`, `amount_p`, `currency`, `amount_orig`, `merchant_raw`, `description`, `ref`, `balance_after_p`, `confirmation` | Every observation of a cash movement: an alert or a statement line. |
| `evidence` | `id`, `kind` (demat mf trade nps), `date`, `asset_class`, `instrument_hint`, `isin`, `plan`, `platform`, `demat`, `direction`, `units`, `amount_p`, `nav`, `currency`, `amount_orig`, `raw_message_id` XOR `document_id`, `instrument_id`, `status`, `note` | Investment facts from mail, SMS and RTA statements. `status` is set by resolve. |
| `nach` | `id`, `raw_message_id`, `date`, `account_id`, `amount_p`, `merchant_raw`, `returned` | NACH confirmations. |
| `balance` | `id`, `account_id`, `ts`, `balance_p`, `kind` (alert statement manual), source FKs | Balance anchors. UNIQUE(account_id, ts, kind). |
| `card_notice` | `id`, `account_id`, `raw_message_id` XOR `document_id`, `received`, `notice` (statement/reminder), `statement_date` (printed), `due_date`, `total_due_p`, `min_due_p`, `credit_limit_p` | Every card statement notice. One bill usually has several: the statement mail, a "statement sent" SMS, and "due by" reminders. |
| `valuation` | `id`, `instrument_id`, `account_id`, `as_of`, `units`, `value_p`, `contributed_p`, `kind`, source FKs, `detail` | Dated EPF, NPS and PPF values. |
| `epf_entry` | `member`, `kind` (contribution claim sms interest), `date`, `due_month`, `wage_month`, `wages_p`, `ee_p`, `er_p`, `eps_p`, `balance_p`, `interest_p`, `para`, `fy`, source FKs | EPF passbook lines and EPFO SMS. |
| `holding_snapshot` | `document_id`, `account_id`, `instrument_id`, `instrument_hint`, `isin`, `as_of`, `units`, `scope` (depository registrar) | Holdings stated by a CAS. |
| `mandate`, `mf_failed`, `unparsed` | | Standing instructions, failed MF orders, and messages no parser understood. |

### 3.4 Ledger (L), recomputed by resolve
| table | columns | keys |
|---|---|---|
| `txn` | `id` (= uid as an integer), `uid`, `account_id`, `ts`, `date` (generated), `direction`, `amount_p` (>0), `currency`, `amount_orig`, `merchant_id`, `merchant_raw`, `category_id`, `kind`, `rail`, `ref`, `counterparty`, `balance_after_p`, `description`, `origin` (alert statement card_statement nach_fill) | UNIQUE(uid); UNIQUE(account_id, ref, direction) WHERE ref is set. uid = hash(account key, network reference, direction) when a reference exists, else hash(account key, date, direction, amount, earliest-received source) at first sight. Facts are processed in received order, so live capture order and a rebuild give the same uid (C12). |
| `txn_source` | `txn_id`, `source_id`, `role` (primary duplicate confirmed amount confirmation nach) | PK(txn_id, source_id, role) |
| `trade` | `id`, `uid`, `account_id` (platform), `instrument_id`, `date`, `type`, `units`, `price`, `amount_p`, `origin` (document evidence alert inferred pending assert epf bank_rule cas_adjust manual), `estimated`, `note` | UNIQUE(uid). uid = hash(origin, creating source key, instrument key, type); corrections by later documents keep it. |
| `trade_source` | `trade_id`, `source_id`, `role` (created confirmed corrected repriced matched) | PK(trade_id, source_id, role) |
| `card_cycle` | `id` (= uid as an integer), `uid`, `account_id`, `statement_date` (printed, else the earliest statement notice; NULL when only reminders were seen), `due_date`, `total_due_p`, `min_due_p`, `credit_limit_p`, `notices` | One per billing cycle. UNIQUE(account_id, due_date). Notices merge on (card, due date). A notice without a due date joins the card's cycle due 10..35 days after its statement date, or an undated one within 10 days. Totals come from the latest statement notice; reminders only fill gaps. |
| `card_cycle_source` | `cycle_id`, `source_id`, `role` (statement/reminder) | Every contributing message or document. |
| `link` | `id`, `kind`, `txn_id`, `other_txn_id` XOR `trade_id`, `amount_p`, `rule` | UNIQUE(kind, txn_id); UNIQUE(kind, other_txn_id) for every kind except refund; UNIQUE(kind, trade_id) |

### 3.5 Analytics-derived (A) and cache (C)
| table | columns |
|---|---|
| `networth_daily` | `date` PK, `invested_value_p`, `cost_p`, `contributions_p`, `cash_p`, `card_outstanding_p`, `total_p`, `by_class` JSON |
| `recurring_stream` | `stream_key` PK, `direction`, `type`, `merchant_id`, `merchant_label`, `category_id`, `account_id`, `rail`, `period`, `period_days`, `amount_p`, `last_amount_p`, `amount_change_p`, `count`, `first_date`, `last_date`, `next_date`, `status` (active late stopped), `monthly_equiv_p`, `computed_at` |
| `recurring_member` | `stream_key`, `txn_uid` (PK both) |
| `price` | `instrument_id`, `date`, `price` (INR per unit, as the feed gave it) |
| `price_factor` | `instrument_id`, `date_from`, `date_to`, `factor`, `fills` (derived by resolve: feed-to-fill calibration) |
| `fx` | `pair`, `date`, `rate` |
| `split_event` | `instrument_id`, `date`, `checked` (cache of split dates) |

## 4. Rules that make data talk

**Kind matrix (C25).** Allowed kinds by account type and direction:

| account, direction | allowed kinds |
|---|---|
| card, debit | spend, investment |
| card, credit | refund, card_payment, income |
| bank or wallet, debit | spend, investment, card_payment, transfer |
| bank or wallet, credit | income, refund, redemption, transfer |

Resolve normalises the unambiguous cases: a card debit is spend, and a card credit that looks like income is a
refund. `v_kind_violations` lists anything else.

**Links.** All link rules are deterministic, and each takes the strongest key first.

| kind | `txn_id` → other side | rule |
|---|---|---|
| `card_settlement` | bank/wallet debit (card_payment) → card credit (card_payment) | same amount, credit 0..5 days later, one-to-one; a debit naming the card's last4 or issuer wins ties. **Enrichment only.** Card paid status comes from card-side credits (C15). |
| `family_transfer` | debit from my account → credit in a `family` account; and family-account debit → credit in my account | same amount, 0..3 days (same reference first). Outbound: the debit becomes spend / Family support. Inbound: the credit is linked (`link_kind = family_transfer`), so analytics treats it as family money, not income (C18) |
| `own_transfer` | debit in one self account → credit in another self account | same network reference, else same amount 0..3 days where one side is classified as an own transfer |
| `investment_funding` | bank debit → Buy/SIP trade | the trade was created from this debit (inferred SIP, pending pool, bank-rule investment), else amount within max(₹3, 1%) and the trade dated −1..+7 days from the debit |
| `redemption_payout` | bank credit → Sell trade | the trade was created from this credit, else amount within max(₹5, 2%) and the credit 0..7 days after the sale |
| `refund` | refund credit → earlier purchase | same account and merchant, within 90 days. Several refunds may point at one purchase while their sum stays ≤ the purchase; `v_ledger.refunded_p` shows the total (C20) |

**Several investors.** One ledger can hold another person's investments (config `gmail.accounts[].investor` on the
mailbox their mail arrives in; nothing in code names a person). Records parsed from that mailbox go to that person's
accounts (`account.investor`; platform accounts are named `<platform> (<name>)`, bank/card accounts first seen there
get the investor too). A trade document (`cas_mf`, `exchange`) or holdings document (`cas_demat`) carries
`payload.investor` (from the registered email the statement states, else the mailbox it arrived in) and is applied
only to that person's trades: registrar windows, depository completion, broker allocation, `v_holdings` splits and
`v_reconciliation` are all per investor. Trades with no account are the user's. `account.owner` (self/family) is a
separate choice: whether the holdings count in the user's totals.

**Household (C18).** `account.owner` comes from config `accounts.owners` (label, key or last4 → `family`).
`account.included` = 1 for my own accounts, and for family accounts only when config `household: true`. Views carry
`owner` and `included`. Analytics excludes `included = 0` unless the API asks for `include_family=1`.

## 5. Views (the read API; all money in paise)

| view | one row per | columns |
|---|---|---|
| `v_ledger` | real money movement | `id, uid, ts, date, month (YYYY-MM), account_id, account_key, account, account_type, owner, included, institution, direction, amount_p, signed_amount_p, currency, amount_orig, kind, category_id, category, category_group_id, category_group, essential, merchant_id, merchant_key, merchant, merchant_kind, merchant_raw, rail (card upi nach imps neft rtgs atm cheque other), ref, counterparty, balance_after_p, description, origin, link_kind, linked_txn_id, linked_trade_id, refunded_p, internal, sources, billed_on (statement date of the card statement that bills the row; its cycle)` |
| `v_spending` | spend or refund (refund negative), internal excluded, included accounts only | `id, uid, date, month, account_id, account, category_group_id, category_group, category_id, category, merchant_id, merchant, amount_p, rail, essential` |
| `v_trades` | trade | `id, uid, date, instrument_id, instrument_key, instrument, asset_class, sub_class, isin, account_id, platform_key, platform, owner, included, investor, type, units, signed_units, price, amount_p, origin, estimated, note, funded_by_txn_id, sources` |
| `v_holdings` | (platform, instrument) with units > 0 | `account_id, account_key, platform, instrument_id, instrument_key, instrument, asset_class, sub_class, units, last_price, price_date, liquid` (no cost or value: FIFO and valuation belong to analytics) |
| `v_prices` | price | `instrument_id, instrument_key, instrument, date, price` (calibrated, see §9), `feed_price` |
| `v_valuations` | dated EPF/NPS/PPF value | `instrument_id, instrument_key, instrument, asset_class, account_id, platform, as_of, units, value_p, contributed_p, kind, detail` |
| `v_epf_transfers` | EPF claims that moved money to a later member ID (a transfer, not a withdrawal) | `member, date, amount_p` |
| `v_epf_contributions` | EPF passbook contributions per member ID | `member, date, due_month, amount_p` |
| `v_card_cycles` | card statement | `cycle_id, cycle_uid, account_id, account_key, card, owner, included, closed, statement_date, start_date (statement_date, else due_date − 20 days), notices, due_date, total_due_p, min_due_p, credit_limit_p, paid_p, paid_date, payments, linked_payments, paid_from, next_statement_date, revised_due_p, revised_at, credited_since_revised_p, status (paid partial unknown unpaid open)`. `revised_due_p` is the card's latest restatement of what is still due on the bill ("Remaining Amount of INR X is due"), sent at `revised_at`; the bill is `paid` once card-side credits after it cover it. Use `start_date` for ordering and windows: `statement_date` is NULL for a reminder-only cycle |
| `v_balance_history` | balance anchor | `account_id, account_key, account, type, owner, included, closed, ts, balance_p, kind, document_id, document_kind, document_from, document_to` (the statement an anchor came from) |
| `v_balances` | account (latest anchor) | `account_id, account_key, account, type, owner, included, closed, balance_p, as_of, kind` |
| `v_month_coverage` | (account, month) in the account's active span | `account_id, account_key, account, month, rows, statement_covered, alert_rows, statement_rows, gap` |
| `v_networth_daily` | day | `SELECT * FROM networth_daily` (written by analytics) |
| `v_links` | link | `id, kind, txn_id, txn_uid, txn_account, txn_date, other_txn_id, other_txn_uid, other_account, other_date, trade_id, trade_uid, instrument, amount_p, rule` |
| `v_link_coverage` | link kind | `kind, eligible, linked` (Health page) |
| `v_kind_violations` | txn breaking the kind matrix | `id, uid, date, account, account_type, direction, kind, amount_p, merchant_raw` |
| `v_provenance` | (ledger row, source) | `entity (txn/trade), entity_id, entity_uid, role, source_kind, source_key, channel, raw_message_id, document_id, line, ref, received, sender, subject, file_name, rule, stored` (`stored` = when finboard stored the message or document, as opposed to `received`, when it was sent) |
| `v_holding_statement` | (person, scope, date, broker, instrument) stated by a statement | `document_id, investor ('' = the user), scope, as_of, account_id, instrument_id, units`. Two statements of the same demat on the same date (a broker's DP holding statement and the depository CAS) count once; the latest stored one wins. Rows within one statement add up. Depository completion, platform allocation and `v_reconciliation` read this, never `holding_snapshot` sums |
| `v_reconciliation` | instrument in the latest depository/registrar statement | `instrument_id, instrument_key, instrument, account_id, platform, scope, as_of, source_units, ledger_units, ok, note` (ok also when units match once purchases from the last 3 days settle) |
| `v_accounts` | account | `account_id, account_key, account, type, institution, last4, owner, status, included, closed, rows, alert_messages, first_date, last_date` (Health: unconfirmed accounts and their row counts) |
| `v_jobs`, `v_unparsed`, `v_sender_coverage`, `v_documents` | data health | as named in `schema.py` |

`state.ledger_version` is an integer, bumped by every resolve in the same transaction. `/api/version` reads it.

## 6. Example queries

Which bank account paid each card bill:
```sql
SELECT b.date paid_on, b.account bank, c.account card, c.amount_p
FROM link l JOIN v_ledger b ON b.id = l.txn_id JOIN v_ledger c ON c.id = l.other_txn_id
WHERE l.kind = 'card_settlement' ORDER BY b.date DESC;
```
What a SIP debit bought, and the documents that prove the units:
```sql
SELECT t.date, t.instrument, t.units, t.price, p.role, p.source_kind, p.file_name
FROM link l JOIN v_trades t ON t.id = l.trade_id JOIN v_provenance p ON p.entity = 'trade' AND p.entity_id = t.id
WHERE l.kind = 'investment_funding' AND l.txn_id = :debit_id;
```
The spending tree for a month (group → category → merchant), exact in paise:
```sql
SELECT category_group, category, merchant, SUM(amount_p) spent_p, COUNT(*) n
FROM v_spending WHERE month = '2026-10' GROUP BY 1, 2, 3 ORDER BY spent_p DESC;
```
Every source behind one ledger row:
```sql
SELECT role, source_kind, source_key, received, sender, subject, file_name FROM v_provenance WHERE entity = 'txn' AND entity_uid = :uid;
```

## 7. Commands
```
python -m finboard rebuild | resolve | replay [sender] | reparse "from:x"   derived data from sources
python -m finboard verify | gate                                            checks against independent truth
python -m finboard balance <amount> [account]                              a manual balance (scripts/set-balance.sh)
python -m finboard tick | nightly | live | history | mail | sms | organize | inbox | snapshot | watch
```
Only jobs that rewrite facts or the ledger hold `<db>.lock`. Capture (each message's facts are written in one
transaction) and network-bound price jobs never take it. The watcher resolves at most once per 30 s, plus once at the
end of a burst, and serves `state.resolve_requested` (set by `POST /api/rules/category`) the same way.

## 8. Not derivable: what must be kept

| data | where | why |
|---|---|---|
| emails and SMS | `raw_message` | Messages can be purged and mail deleted. |
| parsed statements, CAS, tradebooks, passbooks, order histories, crypto ledgers | `document.payload` | Opening a PDF needs Keychain passwords; the payload makes rebuilds offline. The PDFs stay in `data/processed` for re-parsing with new parsers. |
| manual balances | `manual_entry` | Only the user knows them. |
| daily valuations as seen | `snapshot` | That day's prices and balances; history before balance anchors existed. |
| sync cursors, intake seen-list | `state` | Avoid re-downloading. |
| prices, fx, split dates | `price`, `fx`, `split_event` | Re-fetchable, but slow, and old quotes can disappear. |
| dimension ids | dimension tables | URLs and config references. |
| rules | `config.json` | Re-applied every resolve. |

## 9. Operations
- **Services:** `scripts/install-services.sh [--db PATH]` renders the four launchd plists (server, watch, tick, nightly)
  from `deploy/launchd/*.template` with `FINBOARD_DB`. It renders all of them first, then reloads each, and reports
  any that failed to load. `--out DIR` renders without loading (a dry run).
- **Backups:** `python -m finboard backup [--label NAME] [--keep N]` (store/backup.py): SQLite's online backup API into
  `data/backups/<db>-YYYYmmdd-HHMMSS[-label].db`, one file in rollback-journal mode, `quick_check`ed before it is
  renamed into place. It never opens the source through `pipeline.connect`, so it never upgrades it. `restore <file>`
  writes a backup back through the same API under the pipeline lock (after backing up the current file).
- **Schema upgrades:** `schema.create()` runs only when the stored fingerprint differs, in one `BEGIN IMMEDIATE`
  transaction: new tables (`CREATE TABLE IF NOT EXISTS`), `ADDED_COLUMNS` for columns added to an existing table, then
  views. It ends by comparing every table with the declared DDL (`schema.missing_columns`) and rolls back if a column is
  missing. **A new column on an existing table needs an `ADDED_COLUMNS` entry** (nullable or with a constant default:
  SQLite's `ADD COLUMN` rules). A change that `ADD COLUMN` can't express (a new constraint, a type change) needs a table
  rebuild written for it. Check any schema change with `python -m finboard upgrade-check <older.db> --resolve`.
- **Scratch work:** `python -m finboard backup --to /tmp/x.db`, then `FINBOARD_DB=/tmp/x.db python -m finboard ...`.
  The lock file follows the database, so a scratch run never blocks the live pipeline.
- **Gate before a release:** `python -m finboard gate` prints PASS or FAIL with reasons and exits 0 or 1. It passes when
  every `consistency` check passes, plus `alert_rollforward` (≥ 80% of alert-balance pairs within ₹1) and
  `networth_today`. `networth_jumps`, `cas_pre_correction` and `card_cycle_identity` are reported as known
  data-quality items.
- **Feed calibration:** `price_factor` (derived by resolve) scales the price feed inside a holding period where every
  fill differs from the feed by the same factor: a bonus, rights issue or demerger the feed does not undo. `v_prices`
  exposes the calibrated `price` and the raw `feed_price`.

## 10. History
The previous schema (2026, "v2": free-text `txns`/`trades` tables, provenance as concatenated strings) ran until
2026-12-03. Its data was imported with a one-off `migrate` job (removed 2026-12-09, along with its old-vs-new `compare`),
behind a gate comparing old and new on every measure. Everything not derivable was carried over: raw messages, parsed documents, manual balances, the seed sheet
(since removed, 2026-12-08: all trades now come from messages and documents), prices and cursors. The v2 code was then removed. Results of the import (counts and percentages only):

| measure | result |
|---|---|
| cash rows | +0.2% (messages v2 had captured but never ledgered); 0 v2 alerts lost |
| trades | v2's duplicated bank-rule trades removed; units equal for every held instrument except one contribution v2 never parsed |
| holdings value at the same prices | 0.0% difference in every class |
| card dues / bank balances | equal |
| card statement lines | re-imported PDFs merged one-to-one into alerts; the same line in two documents is one row |
