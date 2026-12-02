# Architecture

## Pipeline (one `tick`, every 5 minutes)
```
live      prices for held assets (AMFI, Yahoo, CoinGecko, IBJA, npsnav)
mail      Gmail IMAP, incremental by UID      ─┐  capture: raw_messages (once, immutable)
sms       Messages chat.db, incremental        ├─ process: parsers -> store() -> txns / evidence / epf / nach ...
organize  Gmail: Finance label + archive       │
inbox     documents (mail attachments, ~/Downloads, recognised by content) -> trade_documents, statements
resolve   pipeline.resolve(): the ONLY place derived data is computed, in this order:
            evidence -> card statements -> NACH fill -> bank statements -> one txn per network reference
            -> categories -> trade documents (exchange, tradebook, MF registrar CAS) -> SIP inference
            -> EPF -> confirmed balances -> bank-only investments
snapshot  daily net-worth snapshot
```
`reparse` / `replay` re-run today's parsers over `raw_messages` (no download), then `resolve`.
Design rationale and roadmap: [PIPELINE_DESIGN.md](PIPELINE_DESIGN.md).

## Storage (`data/finance.db`, SQLite WAL)
| table | contents |
|---|---|
| `raw_messages` | every captured email/SMS, raw (the replay source) |
| `trade_documents` | authoritative trade documents (exchange alerts, tradebooks, MF registrar CAS) with their date windows |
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
| Investments | MF registrar CAS → broker tradebook → exchange trade alert → allotment email → fund-house SMS → inferred from bank debit → imported sheet |
| Bank cash | bank account statement → SMS/email alert → NACH-count fill → manual anchor roll-forward |
| Matching keys | bank: network reference (UPI/IMPS RRN, NEFT/RTGS UTR), else account + amount + direction + date window; trades: instrument + side + date ±4d + amount/units; documents: content hash; messages: Message-ID / SMS row |
| Card | card statement (billed amount, incl. surcharge/markup) merged into the alert row (exact time) |
| Holdings check | depository CAS: stocks auto-corrected; MFs flagged |

Rules applied everywhere:
- **One-to-one matching.** One record explains exactly one counterpart (no N-to-1 "explanations").
- **Authoritative windows.** Inside a statement's or tradebook's date range, ledger rows it lacks are removed and
  rows it has but the ledger lacks are added (logged in `missed`, which shows which alert formats are missing).
- **Idempotent.** Everything derived is recomputed from stored source rows each run; a full re-sync changes nothing.
- **Absence is not evidence.** A missing email never deletes a trade unless an authoritative document covers that window.

## Analytics
Metric definitions, hierarchies and the gap list: [DATA_PLAN.md](DATA_PLAN.md). API contract: [API.md](API.md).
- `store.py`: the only reader of storage (schema v3 views); `REQUIRED` lists every view/column used (503 if missing)
- `portfolio.py`: valuation engine: FIFO lots, splits/bonuses, XIRR, realised gains by FY, tax-if-sold-today,
  EPF/NPS/PPF valuation, historical valuation from actual past prices (split-adjustment undone, anchored to fills)
- `frame.py` (ledger rows with stable `{key,label}` dimensions, filters, facets), `cashflow.py` (monthly series,
  per-account month completeness), `hierarchy.py` (trees with comparisons, integer-paise sums), `recurring.py`,
  `investments.py` (net-worth tree, uniform XIRR, allocation, SIPs, contributions, tax), `accounts.py` (balances,
  card cycles, liabilities), `summary.py` (headline metrics with formulas, attention, review queue)
- `materialize.py`: writes `networth_daily` and `recurring_stream` inside resolve; `verify.py`: acceptance checks
- `legacy_v2/`: TEMPORARY v2 analytics for `/api/all` and v2 jobs; deleted at cut-over

## Adding a data source
1. Parse it into the existing record kinds (`txn`, `card_statement`, `mf`, `demat`, `trade`, `nps`, ...) in
   `core/parsers.py` or a new module in `sources/`.
2. Call `core.ingest.store()`; dedupe and precedence are handled downstream.
3. If it's authoritative (a statement/export), store its rows and re-apply them after each sync, like
   `sources/statements.py::reapply_bank_statements` and `sources/tradebook.py::reapply_all`.
4. Add synthetic tests.
