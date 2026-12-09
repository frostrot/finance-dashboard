# Rulings on docs/history/REVIEW.md (round 1)

The judge (main session) verified the evidence for C12, C21, C22 and C25 directly against the live system and DB before
ruling. Every agent must treat these rulings as binding requirements. "Owner" is the workstream that must implement the
remedy. Where a ruling changes the prosecutor's remedy, the change is stated.

Workstreams: **UI** (frontend/, docs/DESIGN.md), **DATA** (analytics/, api/, docs/DATA_PLAN.md, docs/API.md),
**DB** (backend/finboard/v3/, docs/SCHEMA.md, migration/rebuild/verify plumbing), **MAIN** (parsers, mailclass, capture:
gmail.py, sms.py, organize.py, watch.py).

## P0: fix now (the live system is affected)

| # | Ruling | Owner | Notes |
|---|---|---|---|
| C22 | **Upheld, critical.** | DATA | Delete the CORS hook. Reject any Host header other than `127.0.0.1:<port>` / `localhost:<port>` (400). Tests for both. The per-install token is optional; defer it. |
| C21 | **Upheld, critical.** | DATA | `server.py` must serve `frontend/dist` if it exists, else `frontend/legacy/`; `/api/all` must keep working for the legacy UI until the new UI ships (keep a temporary adapter; delete it at UI cut-over). Add a test that builds every endpoint against a fixture DB. MAIN restarts the server once this lands. Standing rule for all agents: never replace a file the running server serves without a working replacement in place. |

## P1: before any cut-over

| # | Ruling | Owner | Remedy as ordered |
|---|---|---|---|
| C23 | **Upheld, critical.** | DATA (UI consumes) | Publish docs/API.md now: endpoints, query grammar (period, filters, group_by, levels), response schemas, error shape, ids. Define responses once in Python (pydantic models or TypedDict + JSON Schema), generate `frontend/src/api/types.gen.ts` from them, and add contract tests on a synthetic v3 DB. The UI mock must validate against the same schema. |
| C12 | **Upheld, critical.** | DB | Deterministic `uid` for every ledger row (txn and trade) from its strongest key, as the prosecutor specified. Resolve upserts by uid (update in place, delete what vanished); links, provenance, URLs and API ids use uid. Test: adding one message changes no other row's uid. |
| C11 | **Upheld, with a change.** | DB | This reverses the judge's earlier approval of the guarded `is_v3` delegation. **No v3 branching inside v2 entry points.** v3 gets its own entry points (e.g. `python -m finboard.v3 <job>`) and its own DB file; cut-over = switch the plists and `FINBOARD_DB` together, then delete v2 (and rename v3/ to its permanent home). Correct SCHEMA.md's status to "in progress" until it is real. |
| C16 | **Upheld.** | DB | Runbook in SCHEMA.md: stop watch and tick (or hold the lock) → migrate into a new file → `finboard verify` on both DBs, with every difference explained → switch the plists + `FINBOARD_DB` and restart together → keep the v2 file read-only for rollback. **Every writer job takes the pipeline lock, including live, snapshot and history** (MAIN fixes cli.py INGEST for v2 now). |
| C6 | **Upheld.** | DATA (verify reads), DB (facts it needs) | (a) Synthetic unit tests for every metric formula, period edges and XIRR against known values; (b) a `finboard verify` command (folio units vs latest CAS, demat vs depository CAS, bank roll-forward vs statement closing, card billed vs statement) with pass/fail counts shown on the Health page; (c) an API smoke test of every endpoint on a synthetic v3 DB. |
| C24 | **Upheld, with the prosecutor's split.** | DB + DATA | The schema owns facts and links (ledger, internal, kind, category tree, coverage counts). Analytics owns valuation and statistics (FIFO, XIRR, net-worth series, recurring), materialised into derived tables during resolve/snapshot, which the API reads. Delete the duplicate in every row of the C24 table. `v_networth_daily` as a computed view is dropped in favour of the materialised table. |
| C26 | **Upheld.** | DB | Resolve runs as one transaction (BEGIN IMMEDIATE … COMMIT, inner SAVEPOINTs, no inner commits) and bumps `ledger_version` in the same transaction. Test: a reader never sees mixed totals. |
| C13 | **Upheld.** | DB | Partial unique indexes as listed. Provenance goes through a unified `source` table so its unique index has no NULLs. Test: a second link for the same row raises. |
| C14 | **Upheld.** | DB | instrument unique on ISIN (name is an alias); merchant identity by (kind, vpa) or a scoped normalised name; category unique on (parent_id, name). Test: seed the default taxonomy. |
| C15 | **Upheld.** | DB + DATA | Card "paid" status = card-side card_payment credits in the cycle, plus the next statement's payments line (authoritative). The bank-side settlement link is enrichment only ("paid from which account"). Link coverage is shown on the Health page. |
| C25 | **Upheld.** | MAIN (classifier), DB (invariant) | MAIN: a card-account debit is never `card_payment` (a purchase paid "via CRED"/UPI-on-card is spend). Fix it now in v2 with tests in two issuers' wordings. DB: the (account type, direction, kind) matrix as a CHECK or a resolve assertion, with violations listed on the Health page. |
| C5 | **Upheld.** | DATA | Check views and columns at server start (refuse to start, or 503 with the list of what's missing); delete the silent column intersection; the UI shows an explicit "unavailable" state, never zero. |
| C27 | **Upheld.** | DATA + UI + DB | URLs, filters and config reference stable keys (`account.key`, ISIN/instrument key, merchant_id, category_id, ledger uid); the API returns `{id, key, label}` for every dimension value; config falls back to names only through alias tables. |
| C17 | **Upheld.** | MAIN (capture), DB (schema) | Key SMS on `message.guid`; keep ROWID only as a cursor hint; detect a cursor reset and rescan, with a Health warning. MAIN changes capture; DB keys raw_message on guid and maps old refs during migration. |

## P2: during the build

| # | Ruling | Owner | Remedy as ordered |
|---|---|---|---|
| C1 | **Upheld.** | UI | Production builds default to http; mock only in DEV or with explicit `?data=mock`, with a persistent "Demo data" banner; a test asserts dist never defaults to mock. |
| C2 | **Upheld.** | UI | A generic expandable TreeTable for any hierarchy node (spend group → category → merchant → rows; income; net worth class → platform → holding → lots), with the path in the URL; added to DESIGN.md. The cross-filter explorer stays as the power tool. |
| C3 | **Upheld (minor).** | UI | One ledger component (Activity), embedded pre-filtered elsewhere; a visible "Cards & loans" section under Accounts; due-soon items in "Needs attention". |
| C4 | **Upheld.** | DATA + UI | `/api/version` (ledger_version from C26), polled every 5-10 s, refetch on change; freshness pill shows the oldest critical feed (mail, SMS, prices); a partial/sparse month pattern; per-account "as of". |
| C7 | **Upheld.** | DATA | Month status from per-account coverage (`v_month_coverage`); per-account gaps returned to the UI. |
| C8 | **Upheld.** | DATA | One XIRR definition at every node (all flows ever under the node + current value); `xirr_basis` and `annualised` flags; flag holdings under 1 year; test that parent = XIRR of the union of the children's flows. |
| C9 | **Upheld.** | DATA | Never drop a balance for being old: keep it with "as of" and a staleness badge, list it in Needs attention; exclusion only via explicit `closed`. |
| C10 | **Upheld (minor).** | DATA + DB | Views expose paise; analytics sums integers; convert at the API boundary; test that every tree node equals the sum of its children exactly. |
| C18 | **Upheld, with a change.** | DB + DATA | The rule is config-driven, not hard-coded: default `household: false` → family accounts are excluded from net worth and cash flow, transfers to them count as "Family support"; the API accepts `include_family=1`. |
| C19 | **Upheld (minor).** | MAIN (capture), DB (CHECK) | Normalise capture timestamps to `YYYY-MM-DDTHH:MM:SS` in a configurable institution time zone (default Asia/Kolkata); DB adds the CHECK and normalises during migration. |
| C20 | **Upheld (minor).** | DB | Refunds can be many-to-one with sum ≤ original; expose `refunded_p` on the debit. |

## Process
- The prosecutor reviews again after the next milestone (API.md + v3 migrate/verify on a scratch copy + first UI build).
- Agents report remedies by charge number to the main session.

---

# Round 2 rulings (on docs/history/REVIEW-2.md)

The judge verified N10 live (attacker Host gets 400, no CORS headers) and the lock regression behind N7 before ruling.

## Cut-over blockers (all must be closed and re-verified before cut-over)

| # | Ruling | Owner | Order |
|---|---|---|---|
| N1 | **Upheld, critical.** | DB (+UI for dist) | install-services.sh renders v3 plists (from templates parameterised by schema/DB path), so the switch cannot undo itself. The runbook builds `frontend/dist`, runs check-dist + console-errors + screenshots against the migrated DB on a scratch port **before** the switch, and checks Host/CORS and `/` after. The server never serves the legacy UI on a v3 DB (no dist → 503 page saying "run npm run build"). Rollback rewritten and tested on a scratch copy (v2 plists + the untouched, writable v2 file). |
| N2 | **Upheld.** | DATA | EPF/NPS/PPF valued per member/account (latest passbook *per member ID*; a closed member's last balance stays, or carries a closure/transfer). verify gains a "no unexplained day-on-day jump > X% in networth_daily" check over the full history. |
| C17 | **Upheld (new defect).** | MAIN (done, v2) + DB (v3) | v2 `sms._known` now requires identical text for any match, so a reused ROWID can never suppress a new SMS (done; test). v3 capture must use the same rule. The cursor reset is shown on Health (DATA). |
| C12 | **Upheld (partial).** | DB | uid = hash(account key, network ref, direction) when a ref exists, else (account key, date, direction, amount_p, earliest received source). Facts are processed in received order. Resolve upserts by uid (update in place, delete what vanished). Test: live capture order (SMS before email) and a rebuild give identical uids. |
| N4 | **Upheld, with a change.** | DB | Account identity from a canonical institution id (not the parser's spelling); merge the split card. Accounts seen only in a single alert are **not silently excluded** (C9 principle). They are `unconfirmed`: listed on Health and in Needs attention with a badge, excluded from totals until confirmed in config (`accounts.confirmed`), and the exclusion is visible wherever a total is shown. |
| N3 | **Upheld.** | DATA | verify adds independent checks: bank roll-forward between *alert-reported* balances (the 1,471 unused), CAS-vs-ledger **before** authority correction, statement-internal checks marked "by construction". Pass thresholds written into the runbook. |
| N7 | **Upheld; partly MAIN's own regression from C16.** | MAIN (done) + DB | MAIN: the lock is per database file (`<db>.lock`); network-bound `live`/`history` no longer take it (done; test). DB: v3 jobs fetch over the network outside the lock and pass their DB path to `pipeline_lock`. The watcher coalesces resolves (at most one per 30 s, plus one at the end of a burst), and materialize recomputes networth_daily only from the earliest changed date forward. |

## After cut-over (scheduled, not blocking)

| # | Ruling | Owner |
|---|---|---|
| N10 | **Dismissed** as a security defect (verified live); the server restarts on current code at cut-over. | — |
| C4/N8 | **Upheld.** Feed timestamps compared as datetimes; a feed that has never reported counts as the oldest. (Small: do it now.) | DATA |
| C23 | **Upheld (partial).** Close the 29 untyped holes; the UI stops reading through untyped helpers. | DATA + UI |
| C24 | **Upheld (partial).** One taxonomy definition (the schema seeds from analytics/taxonomy.py, or the reverse; one place). | DB + DATA |
| N5 | **Upheld.** Refund linking beyond 17/221 (same merchant, amount ≤ original, within 90 days); category spend nets linked refunds. | DB + DATA |
| N6 | **Upheld.** The UI surfaces /api/review/uncategorised with one-click "make this a rule" (writes config category_rules). | UI |
| N9 | **Upheld.** Trim: Overview at most 4 sections on a phone; Needs attention shows the top 5 by money impact plus "show all"; the spending breakdown appears once on Cash flow; months with no real income have no savings rate. | UI |
| N11 | **Upheld.** The mock follows contract semantics (no group literally named "none"). | UI |

## User decisions (2026-12-01), binding configuration
- **A family member's bank account** whose alerts reach the user is marked `family` in config `accounts.owners` (matched by full account key, never by bare last4). Inbound transfers from it are family support, not income and not netted against spending.
- **Money received from people is not income**: it is netted against spending (config `analytics.people_credits = "net_against_spend"`). DATA implements it; the spending tree shows "received back" as a negative line where it nets.
- **Essential spending**: the judge decides on the default Essentials group (Rent & Housing, Groceries, Bills & Utilities, Health, Insurance, Education, Fuel, EMI & Loans).
- **Emergency fund target: 12 months** of essential spend.
- **EPF is not counted in the savings rate** (payroll_classes = EPF; already the definition).
- **Card limits come from card statements** (config card_limits removed; DATA reads card_cycle.credit_limit_p, latest per card).
- **Goal: FIRE**, i.e. ₹5,00,000/month of passive income in today's money (`analytics.goals.fire.monthly_passive_income`). DATA computes: target corpus = 12 × 5L ÷ SWR (default 3.5%, configurable), inflation-adjusted (default 6%) to show the target in today's and future rupees; progress = investable net worth (excluding the primary residence and illiquid unlisted, configurable) ÷ target; years to FI from the trailing-12-month net investing and an expected real return (default 5%, configurable); required monthly investment to reach FI by a target age/year if one is set. Every assumption is shown and editable in config. UI: a "Goal: Financial independence" card on Overview plus a section with the projection chart.
- **Delete everything old at cut-over** (legacy UI including the user's uncommitted edits, v2 code, legacy_v2, /api/all).

# Round 2 follow-up: verify thresholds and the cut-over gate (2026-12-02)

The independent checks are new. The data gaps they expose (CAS disagreements, price mapping on fill days, card ledgers
missing statement lines) exist equally in v2, which never measured them. Blocking cut-over on them would keep the user
on the system that hides them. Ruling:

- **Cut-over gate** = `compare --gate` passes (v3 equals or improves v2 on every compared measure) + every
  `consistency` check passes + `alert_rollforward` passes (≥ 80%, currently 91.2%) + `networth_today` passes.
- **Known data-quality items** (reported on Health with an owner; they do not block cut-over; each must be worked
  down after cut-over):
  - `networth_jumps` (12 unexplained days, all trade days with fill price far from feed price): instrument-to-price-feed
    mapping. Owner: DB (market.py). Target: 0 unexplained days.
  - `cas_pre_correction` (32/43 = 74%; the authority correction already makes the final ledger agree, adjustments
    total 0.1% of investments): each of the 11 investigated. Owner: DB + MAIN (parsers). Target: ≥ 90%.
  - `card_cycle_identity` (22%): first re-import the card statement PDFs through the v3 inbox at cut-over (the user
    runs it; Keychain), then re-measure. Owner: DB. Target: ≥ 80%.
- Thresholds as proposed by DATA stand.
