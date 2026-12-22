# Architecture

finboard is one SQLite file (`data/finboard.db`, WAL), one Python package (`backend/finboard`) and one UI bundle
(`frontend/dist`). Data flows in one direction:

```
 sources (immutable)          facts (rebuilt by replay)          ledger (recomputed by resolve)        reads
 ─────────────────────        ─────────────────────────          ──────────────────────────────        ─────
 raw_message  (mail, SMS)  ─▶ txn_fact, evidence, nach,     ─▶   txn, trade, card_cycle          ─▶   views (v_ledger,
 document     (statements,    balance, card_notice,              txn_source / trade_source            v_trades, ...) ─▶
              CAS, passbooks,  valuation, epf_entry,             (provenance via `source`)            analytics ─▶ API ─▶ UI
              tradebooks)      holding_snapshot, ...             link (settlements, transfers,
 manual_entry, config.json                                        funding, refunds)
```

- **Sources** are never deleted. Every email and SMS is captured once (`store/store.py: capture`). Every recognised
  document is stored with its parsed payload (`store/documents.py: save`), so a rebuild needs no PDF and no password.
- **Facts** are what each source says, keyed to it. Re-processing a message replaces only that message's facts.
- **Ledger** is derived by `store/pipeline.py: resolve()` in one transaction. Rows have deterministic ids, so a resolve
  only writes what changed, and readers see either the old ledger or the new one. `python -m finboard rebuild`
  recreates facts and ledger from sources, and gives the same ids.

The schema, every table and view, and the identity rules are in [SCHEMA.md](SCHEMA.md). This page is the flow.

## Jobs (`python -m finboard <job>`)
| job | does | lock |
|---|---|---|
| `watch` (always on) | new SMS within seconds, new Gmail within ~30 s; captures, then requests a resolve (coalesced: at most one per 30 s plus one at the end of a burst) | resolve only |
| `tick` (every 5 min) | `live` prices → `mail` → `sms` → `organize` (Gmail labels) → `inbox` (documents) → `resolve` → `snapshot` | inbox, resolve |
| `nightly` (02:30) | `history` (full price history) + tick + `verify` | as above |
| `rebuild`, `replay`, `reparse` | re-derive facts from sources with today's parsers, then resolve | yes |
| `verify`, `gate` | acceptance checks against independent truth (statements, CAS) | no |

Only database rewrites take the per-database lock (`<db>.lock`). Network fetches (prices, IMAP) and capture never
hold it, so the watcher is never blocked by a slow feed. A category rule saved from the UI sets
`state.resolve_requested`; the watcher serves it through the same coalesced resolve.

## Resolve: one ordered pass
```
accounts + categories from config   (ownership, display names, confirmation, category groups)
cash        alerts (received order; one row per network reference; SMS/email twins merged)
            → card statements (one line per statement across copies; matched one-to-one to alerts; billed amount adopted)
            → NACH fill → bank statements (authoritative in their window) → one row per reference
uids        (account, network reference, direction) or (account, date, direction, amount, first source)
card cycles statement + reminder notices → one cycle per (card, due date)
trades      trade alerts → evidence (depository movements, MF allotments)
            → authoritative documents (exchange → tradebook → registrar CAS) → corporate actions (bonus/split from the
            unadjusted price's overnight ratio + the statement, typed by message or ISIN; demerger credits) → depository
            holdings correction
classify    kind, category, merchant, payment rail (config rules; kind matrix per account type)
            → SIP inference from bank debits → EPF → confirmed balances (config, and balances statements state)
            → bank-only investments (config) → PPF deposits from bank debits
links       card settlement, family / own transfers, investment funding, redemption payout, refunds
calibration feed-to-fill price factors (corporate actions the price feed misses)
sync        upsert by uid into the real tables; ledger_version bumps only when something changed
materialize analytics-owned tables (net-worth series, recurring streams), from the earliest changed date
```

## Source precedence (the same event seen by several sources)
Sources describe the same event differently (bank: debit date; fund house: NAV date; broker: trade date), so they are
**merged, never summed**.

| Domain | Highest → lowest |
|---|---|
| Investments | MF registrar CAS → broker tradebook → exchange trade alert → allotment email → fund-house SMS → inferred from a bank debit |
| Bank cash | bank account statement → SMS/email alert → NACH-count fill → manual balance |
| Card | card statement (billed amount, including surcharge and markup) merged into the alert row (exact time, merchant) |
| Holdings check | depository CAS corrects stock units; registrar CAS is exact for MF units |

Matching keys, strongest first: bank rows use the network reference (UPI/IMPS RRN, NEFT/RTGS UTR), then account +
amount + direction + date window. Trades use instrument + side + date ±4 days + amount/units. Documents use the
content hash. Messages use Message-ID or the Messages guid. Rules applied everywhere:
- **One-to-one matching.** One record explains exactly one counterpart.
- **Authoritative windows.** Inside a statement's or tradebook's date range, the ledger is exactly the document.
- **Absence is not evidence.** A missing email never deletes anything unless an authoritative document covers that
  window.
- **Provenance is kept.** Every merge leaves a `txn_source` / `trade_source` row with its role (primary, duplicate,
  confirmed, amount, confirmation, corrected, ...).

## Analytics and API
`analytics/` reads the views only (through `analytics/store.py`) and owns valuation and statistics: FIFO lots, XIRR,
tax estimates, the net-worth series, recurring payments, goals and the `verify` checks. Money stays in integer paise
until the API boundary. `api/server.py` serves the JSON API ([API.md](API.md)) and the UI bundle, on 127.0.0.1 only
(Host header checked, no CORS). One request computes at a time (SQLite reads from many threads stall each other) and each
opens and closes its own connection; an answer is reused until the database, the config or the day changes.

`analytics/benchmark.py` replays the same purchases and sales into one index fund, whose NAVs the `live` job keeps in
`fx` as `BENCH:<AMFI code>`. Stored card statements are read again, a few per tick, when the parser learns new terms
(`store/inbox.refresh_card_terms`): only missing terms are filled.

## Adding a data source
1. A message format: add a parser in `core/parsers/` that returns records with a `kind`, plus a synthetic test.
   `store/store.py` turns records into facts.
2. A document format: parse it in `sources/` (text in, rows out), then route it in `store/inbox.py` to
   `documents.save(kind, ...)`. Its facts come from `store/documents.py: expand`, and trade documents are applied by
   `store/authority.py`.
3. Never write ledger tables directly. Resolve derives them.
