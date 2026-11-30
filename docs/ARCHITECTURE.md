# Architecture

## Pipeline (one `tick`, every 5 minutes)
```
live      prices for held assets (AMFI, Yahoo, CoinGecko, IBJA, npsnav)
mail      Gmail IMAP (all mailboxes, incremental by UID)  ─┐
sms       Messages chat.db (incremental by ROWID)          ├─> parsers ─> store() ─> txns / evidence / trades
organize  Gmail: Finance label + archive (read/label only) │
inbox     PDFs/CSVs (saved from mail, or ~/Downloads)     ─┘
          then, after every alert sync (idempotent, re-applied each time):
            dedupe_statements -> bank statements -> tradebooks -> NACH fill -> SIP inference -> recategorize
snapshot  daily net-worth snapshot
```

## Storage (`data/finance.db`, SQLite WAL)
| table | contents |
|---|---|
| `trades` | investment ledger (Buy/Sell/SIP/Bonus/Split/Interest), with `source` provenance |
| `txns` | bank and card transactions, with `source` (gmail/sms/statement/bank_statement/nach) |
| `evidence` | investment facts from mail/SMS (demat movements, MF allotments), reconciled into `trades` |
| `account_balances` | confirmed balances (alerts, statements, manual) and card statement dues |
| `prices`, `fx`, `assets` | market data and pricing rules |
| `nach`, `missed`, `unparsed`, `state`, `runs`, `snapshots` | reconciliation aids, audit, job log |

## Source precedence (same transaction seen by several sources)
Sources report the same event differently (bank: debit date; fund house: NAV date; broker: trade date), so they
are **merged, never summed**.

| Domain | Highest → lowest |
|---|---|
| Investments | broker tradebook / CAS → allotment email → fund-house SMS → inferred from bank debit (SIP amount match) → imported sheet |
| Bank cash | bank account statement → SMS/email alert → NACH-count fill → manual anchor roll-forward |
| Card | card statement (billed amount, incl. surcharge/markup) merged into the alert row (exact time) |
| Holdings check | depository CAS: stocks auto-corrected; MFs flagged |

Rules applied everywhere:
- **One-to-one matching.** One record explains exactly one counterpart (no N-to-1 "explanations").
- **Authoritative windows.** Inside a statement's or tradebook's date range, ledger rows it lacks are removed and
  rows it has but the ledger lacks are added (logged in `missed`, which shows which alert formats are missing).
- **Idempotent.** Everything derived is recomputed from stored source rows each run; a full re-sync changes nothing.
- **Absence is not evidence.** A missing email never deletes a trade unless an authoritative document covers that window.

## Analytics
- `portfolio.py`: FIFO lots, splits/bonuses, XIRR (bisection), realised gains by FY, tax-if-sold-today estimate,
  historical net worth from actual past prices (split-adjustment undone, anchored to real fills)
- `cashflow.py`: income/spend/savings by month, categories, budgets, subscriptions (amount-clustered cadence
  detection), anomalies, card dues (billed vs unbilled), bank balance roll-forward with measured drift

## Adding a data source
1. Parse it into the existing record kinds (`txn`, `card_statement`, `mf`, `demat`, `trade`, `nps`, ...) in
   `core/parsers.py` or a new module in `sources/`.
2. Call `core.ingest.store()`; dedupe and precedence are handled downstream.
3. If it's authoritative (a statement/export), store its rows and re-apply them after each sync, like
   `sources/statements.py::reapply_bank_statements` and `sources/tradebook.py::reapply_all`.
4. Add synthetic tests.
