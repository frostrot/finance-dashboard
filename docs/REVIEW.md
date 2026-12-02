# Review: the case against the current rebuild plans (prosecution brief)

Scope: docs/DESIGN.md + frontend/src (UI), docs/DATA_PLAN.md + backend/finboard/analytics/* + api/server.py (data),
docs/SCHEMA.md + backend/finboard/v3/ (DB), as of 2026-12-01 ~06:20 local, work in progress. Evidence comes from the
working tree (`git status` / `git diff`), the running launchd services, and **read-only** counts on data/finance.db.
No personal values are quoted. Line numbers refer to the files as they stood when read; several files changed during
the review (noted where it matters).

## Summary of the verdict sought

The three plans are individually competent but are being built on **three different foundations at once**: the UI
against the defunct v2 `/api/all` shape plus a synthetic mock, the analytics against v3 views that do not exist yet,
and the schema in a new `v3` package that a document already calls "implemented". Nobody owns the contract between
them (docs/API.md is cited by two agents and does not exist), and every derived figure now has two planned
implementations (a SQL view and a Python module) that will disagree. Meanwhile the **live dashboard is broken right
now**, and the API answers any web page whose origin starts with `http://localhost`, including attacker domains. The
court should order: (1) restore the live UI immediately and fix the CORS/Host check; (2) freeze a single typed API
contract with generated TS types before more UI work; (3) assign each derived metric exactly one owner (view *or*
Python, not both); (4) make ledger identities stable and the schema's uniqueness constraints actually enforce
one-to-one matching; (5) require money-logic tests against independent truth and a written cut-over plan before v3
touches the live database.

---

## UI (docs/DESIGN.md, frontend/)

### C1. A production build would show fabricated money as if it were the user's
- **Severity:** major
- **Violates:** CLAUDE.md "validate money logic against an independent truth"; basic trust in a finance UI; req 6 (private, real data).
- **Evidence:** `frontend/src/api/source.ts:20-30`: the source is `?data=` → sessionStorage → `VITE_DATA_SOURCE`, "else mock". `http.ts` rejects every call ("not wired"). `api/mock.ts` generates a fictional investor deterministically. `App.tsx` never shows which source is active: `source` sits in the context and no view renders it (grep finds no banner). The footer still says "Local and private: data stays on this Mac" above synthetic numbers. `?data=mock` also persists in sessionStorage, so a deep link keeps the user on fake data across reloads.
- **Why it matters:** the first `npm run build` deployed to :8765 would show a plausible net worth that is not the user's. That is the worst failure a finance dashboard can have, and nothing on screen would reveal it.
- **Remedy:** default to `http` in every production build. Allow mock only under `import.meta.env.DEV` or an explicit `?data=mock`, and then show a persistent "Demo data, not yours" banner plus a tinted header. Add a build-time assertion (or a test) that `dist/` never defaults to mock.
- **Defence:** "It's a stopgap until the API exists." **Rebuttal:** stopgaps get shipped, and here the "unbuilt" 503 path makes a quick build the obvious fix. The guard costs about five lines.

### C2. The hierarchy the user asked for is not in the UI plan
- **Severity:** major
- **Violates:** req 3 ("hierarchical expansion/grouping" of the crucial dimensions); DESIGN principle 2.
- **Evidence:** DESIGN.md IA (lines ~106-118) offers flat views: a Cash flow "explorer (month x category x merchant x account cross-filter)" and an Investments pivot "(class | platform | holding)". It has no expandable tree. In frontend/src, grep for `children|expand|tree` in views finds only the class/platform segmented control (`Investments.tsx:23,55`). `types.ts` has no node type. Meanwhile the data agent built exactly that tree (`analytics/hierarchy.py`: group → category → merchant with `share`, `compare`, `budget`, `filters`, `children`; `investments.networth_tree`: net worth → class → platform → instrument), and nothing consumes it.
- **Why it matters:** the user's central "data depth" requirement falls between two agents: one has the tree, the other renders flat lists.
- **Remedy:** add a single generic `TreeTable` / expandable `BarList` component that renders any hierarchy node (same fields at every level). Use it for Spending (group → category → merchant → rows), Income, and Net worth (class → platform → holding → lots). Make the expand/collapse path URL state (`?path=Lifestyle/Food`). Put it in DESIGN.md's component inventory and IA.
- **Defence:** "Cross-filtering is more powerful than trees." **Rebuttal:** keep both. The user asked for hierarchy explicitly, and a tree is the low-overwhelm entry point; the cross-filter explorer is the power tool behind it.

### C3. The IA has three ledger surfaces and no home for liabilities
- **Severity:** minor
- **Violates:** req 2 ("NOT overwhelming and EASY to navigate").
- **Evidence:** DESIGN.md IA: transactions are listed in the Cash flow explorer, in `/accounts/:name` ("one account's ledger"), and in `/activity` ("every drill-down lands here"). Overview has six blocks (hero, trend, allocation + this month, needs attention, key numbers, accounts), although the sources table says "Overview tells the story in 5 sections". The data agent computes card cycles, due dates, minimum due, utilisation and EMI streams (`accounts.liabilities`, SCHEMA `v_card_cycles`), and the IA has no place that owns "what do I owe and when".
- **Remedy:** one ledger component (Activity) that every other page links into with filters; `/accounts/:id` becomes a header plus an embedded, pre-filtered Activity. Put "Cards & loans" (dues calendar, utilisation, EMIs) under Accounts as a visible section, and surface due-soon items in "Needs attention".
- **Defence:** "Account pages need their own ledger." **Rebuttal:** they need a *filtered* ledger, which is the same component; two implementations will drift in columns, sorting and drawers.

### C4. Freshness signals don't match a near-real-time pipeline
- **Severity:** major
- **Violates:** req 6 (near-real-time ingestion); DESIGN principle 3 (traceable numbers).
- **Evidence:** the header pill reads only `health.gmail_last_sync` (`App.tsx:68`). SMS (the watcher checks every 3 s), prices, per-account staleness and statement coverage don't reach it. `DataContext.tsx` polls every 60 s, the server caches `/api/all` for 30 s and history for 30 min (`server.py:39,82`), so a new SMS shows up after 3-90 s and the history chart's last point can be 30 min behind. Partial or sparse months are computed (`cashflow.completeness`), but DESIGN.md has no visual treatment for them, so a half-captured month reads as "spent less".
- **Remedy:** expose a cheap `/api/version` that returns a ledger version stamp, bumped by `resolve()`. The UI polls it every 5-10 s and refetches only on change. The pill shows the *oldest* critical feed (mail, SMS, prices) with a per-source tooltip. DESIGN.md gets a "partial/sparse month" pattern (hatched bar plus label) and a per-account "as of" line.
- **Defence:** "60 s is fine for a personal dashboard." **Rebuttal:** then the watcher, which costs an always-on process and an IMAP connection, buys nothing visible. Polling a version stamp is cheaper than refetching the whole snapshot every minute.

---

## DATA (docs/DATA_PLAN.md, backend/finboard/analytics/)

### C5. The storage seam fails silently on financial data
- **Severity:** major
- **Violates:** CLAUDE.md "never silently dropped"; req 4 (data must talk to each other).
- **Evidence:** `analytics/store.py` header: "until they exist the dependent figure degrades (empty list / None) instead of failing". `store.txns` selects `[c for c in LEDGER_COLS if c in _cols(con, "v_ledger")]` (~line 36). If the view lacks `internal` or `link_kind`, the column silently disappears: downstream code either raises KeyError or counts internal movements as spend. `networth_daily`, `month_coverage`, `provenance`, `valuations`, `reconciliation` and `health` return `[]` when a view is missing. Worse, `store.health` reads `v_jobs`, `v_unparsed`, `v_sender_coverage`, `v_documents`, and `store` also reads `v_valuations` and `v_reconciliation`. **None of these six appears in SCHEMA.md §5.** So the Data Health page would show "nothing wrong" exactly when the schema is incomplete.
- **Remedy:** at server start, check every view and column the store needs and refuse to start (or serve a 503 with the list) when one is missing. Delete the column intersection. Put the extra views into SCHEMA.md §5 or drop them from store.py. Add a test that runs every store function against a freshly created v3 DB.
- **Defence:** "Graceful degradation keeps the UI up during development." **Rebuttal:** a dashboard that shows a lower net worth or an empty health page without saying why is not graceful. Fail loudly in dev, and show an explicit "unavailable" state in the UI.

### C6. No money logic is tested, let alone against independent truth
- **Severity:** major
- **Violates:** CLAUDE.md "Validate money logic against an independent truth"; req 6 (deterministic).
- **Evidence:** `backend/tests/` has test_api, test_authority, test_mailclass, test_parsers, test_pipeline. Only one test touches analytics-adjacent code. Periods, hierarchy, cashflow definitions, recurring detection, XIRR, FIFO, tax, card billed/unbilled and balance roll-forward have **zero tests**. `test_api.py` tests only static-file serving. The suite passes (98 tests) while `server.py:37` calls `cashflow.compute`, which no longer exists (see C21). Neither DATA_PLAN.md nor SCHEMA.md defines an acceptance check against a statement balance, a CAS or a tradebook. SCHEMA's only test is "two rebuilds give byte-identical ledger tables", which proves idempotence, not correctness.
- **Remedy:** (a) Synthetic unit tests for every formula in the cashflow docstring, for period edges (FY boundary, Feb, partial current month, `prev` and `yoy` on a partial window), and for XIRR against known values (spreadsheet XIRR on fixed flows). (b) A `finboard verify` command, run nightly and shown in Health: units per folio vs the latest CAS, demat holdings vs the depository CAS, bank roll-forward vs statement closing balance, card billed vs statement total, reported as counts and pass/fail. (c) An API smoke test that builds every endpoint against a synthetic v3 DB.
- **Defence:** "The engine is ported from v2, which was validated." **Rebuttal:** cashflow.py was rewritten (367 lines changed in the diff), and portfolio.py and accounts.py now read through a new seam. Ported logic on a new schema is new logic.

### C7. Month completeness ignores the per-account coverage the plan itself asked for
- **Severity:** major
- **Violates:** DATA_PLAN.md §1.4 ("per month and account: row count, statement coverage … so partial months are flagged"); money correctness.
- **Evidence:** `cashflow.completeness` (lines 50-60) labels a month "sparse" only when *all accounts together* have fewer than 0.5 x the median row count. If one bank's alerts stop for a month (a parser regression, or a lost SMS forward) while the cards keep flowing, the month stays "complete" and feeds burn, averages and comparisons. SCHEMA.md specifies `v_month_coverage` per (account, month) with `statement_covered` and `gap`, and grep shows no analytics module uses `month_coverage`.
- **Remedy:** derive month status from `v_month_coverage`: a month is complete only if every account active in that span has rows (or a statement covering it). Return per-account gaps in the series so the UI can say "Bank X has no data for Oct".
- **Defence:** "A global median is simple and robust." **Rebuttal:** it is robust against the wrong failure. The failure that actually happens is one source going quiet, and that is exactly what it hides.

### C8. XIRR is computed on different bases at different levels of the same tree
- **Severity:** major
- **Violates:** money correctness; DESIGN principle 3 (numbers must reconcile and be explainable).
- **Evidence:** `investments._row` (lines 22-29) builds XIRR from the flows of *currently held* assets only. For `group_by="class"` it is overwritten with the engine's class XIRR, which "includes flows of fully sold assets" (line 53 comment). Platform rows keep the held-only basis, and instrument rows use a third (engine per-holding) basis. In one drill-down (class → platform → instrument), the parent's XIRR therefore includes realised exits and the children's do not. `portfolio.xirr` also picks, among multiple roots, the one "closest to a realistic return" (0.1): a heuristic, not a definition. Positions held under a year are annualised without a flag.
- **Remedy:** define once (DATA_PLAN §metrics) that XIRR at any node = all dated flows of every instrument ever held under that node + current value. Apply it uniformly. Return `xirr_basis` and `annualised` flags, and suppress or flag XIRR for holding periods under ~1 year. Add a test that the class-level figure equals the XIRR of the union of its children's flows.
- **Defence:** "Including sold assets at platform level is expensive." **Rebuttal:** it is a dict lookup over flows the engine already replays (`flows_by_asset`). This is a correctness choice, not a performance one.

### C9. Quiet accounts silently drop out of cash and liabilities
- **Severity:** major
- **Violates:** money correctness; "absence is not evidence" (ARCHITECTURE.md).
- **Evidence:** `accounts.py` marks a bank account stale after 30 days without a row or anchor, and a card after 60. `summary.liquid_assets` (line 22, 25) sums cash only over non-stale banks. `accounts.liabilities` totals only non-stale cards (line 80), and so does `investments.networth_tree` (line 126). A dormant savings account still holds its balance, and a card with an unpaid bill and no new spend is exactly the overdue case. Both vanish from the totals.
- **Remedy:** never drop a balance because it is old. Keep it in the total with an "as of <date>" and a staleness badge, and list stale accounts in "Needs attention". Excluding an account should take an explicit config flag (`accounts.closed`), or `account.closed` in SCHEMA.
- **Defence:** "Stale balances may be wrong." **Rebuttal:** then say so. A wrong-but-labelled balance is better than a silent zero, and silently shrinking liabilities overstates net worth.

### C10. Paise precision is designed into the schema and thrown away in analytics
- **Severity:** minor
- **Violates:** SCHEMA principle 3 ("Money is exact").
- **Evidence:** SCHEMA views expose `amount_p / 100.0`, and every analytics module sums Python floats of rupees (`cashflow.monthly`, `frame.query` debit/credit totals, `hierarchy._sums`). Hierarchy shares and the node-sum equals parent-sum property then depend on float accumulation order.
- **Remedy:** expose `amount_p` in the views, sum integers in analytics, and convert to rupees once at the API boundary. Test that every tree node equals the sum of its children exactly.
- **Defence:** "Rounding errors are sub-paisa." **Rebuttal:** they are, until the equality checks in C6 compare totals, and then they become flaky tests. Summing integers costs nothing.

---

## DB (docs/SCHEMA.md, backend/finboard/v3/)

### C11. SCHEMA.md claims "implemented" and "no backward compatibility"; neither is true
- **Severity:** major
- **Violates:** req 5 (fresh build, no backward compatibility); honest status reporting.
- **Evidence:** SCHEMA.md:3 says "Status: **implemented** in `backend/finboard/core/schema.py`". That file does not exist. `python -m finboard migrate` and `rebuild` don't exist in cli.py. What does exist is `backend/finboard/v3/__init__.py`, whose docstring says "the v2 entry points delegate here only for a v3 database (see `is_v3`)". That is a runtime dual-path, the backward-compatibility layer SCHEMA.md:4-5 says does not exist, and every entry point will need it.
- **Remedy:** correct the status to "proposed". Build v3 as *the* package, against a new DB file, and cut over by switching `FINBOARD_DB` (see C16). Don't let `is_v3` branching spread through the v2 entry points.
- **Defence:** "Dual-path lets the live system keep running during the build." **Rebuttal:** a separate DB file plus an atomic switch gives the same safety without permanent branches in every entry point.

### C12. Ledger row ids are not stable, yet links, provenance, URLs and recurring all hang off them
- **Severity:** critical
- **Violates:** req 4 ("data must talk to each other"); SCHEMA principle 6 (stable ids only for dimensions).
- **Evidence:** SCHEMA §1.1: ledger rows are "recomputed by `pipeline.resolve()`", and `rebuild` "empties facts + ledger". `txn` and `trade` have only an INTEGER PK with no natural key (SCHEMA.md:120-122), while `link`, `txn_source`, `trade_source`, `txn.recurring_id` and the UI (`?holding=`, transaction drawers, `/api/txns` ids) all reference those ids. The churn already happens in v2: on the live DB, 59 trades (inferred SIP, pending MF, assert, EPF) and 21 NACH-fill txns are deleted and reinserted on every resolve, which runs after each new SMS via the watcher (avg 2.5 s, 126 runs in 3 days). "Two rebuilds give byte-identical tables" holds only for identical input. One new message inserted mid-history shifts every later id.
- **Remedy:** give every ledger row a deterministic identity derived from its strongest key: `txn.uid = hash(account_key, ref)` when a network reference exists, else `hash(account_key, date, direction, amount_p, primary source ref)`; `trade.uid = hash(account_key, instrument_key, date, type, units)`. Upsert by `uid` in resolve (update in place, delete what disappeared) instead of delete-all/insert-all. Use `uid` in URLs and in link and provenance rows. Test: adding one message does not change the uid of any other row.
- **Defence:** "Ids are internal, and the UI can use filters." **Rebuttal:** SCHEMA's own headline feature ("follow a rupee", §6) is id joins, and the DESIGN drawers are id deep links. Unstable ids make both features flicker every few seconds.

### C13. The uniqueness constraints don't enforce what the house rules require
- **Severity:** major
- **Violates:** CLAUDE.md "Matching between sources is one-to-one" and "merge on the strongest key".
- **Evidence:** SQLite treats NULLs in a UNIQUE index as distinct. `link` UNIQUE(`kind`,`txn_id`,`other_txn_id`,`trade_id`) (SCHEMA.md:124): one of the last two columns is always NULL, so the constraint never rejects a duplicate, and it never expressed one-to-one in the first place (the same card credit can be the `other_txn_id` of two settlements). `trade_source` has a 7-column UNIQUE with 4 nullable FKs, which dedupes almost nothing. `txn` gets `idx(ref)`, not a UNIQUE (account_id, ref). The ref is the strongest bank key, carried by 2,715 of 5,299 v2 rows (51%).
- **Remedy:** partial unique indexes: `UNIQUE(kind, txn_id)`, `UNIQUE(kind, other_txn_id) WHERE other_txn_id IS NOT NULL`, `UNIQUE(kind, trade_id) WHERE trade_id IS NOT NULL`, `UNIQUE(account_id, ref) WHERE ref IS NOT NULL` on txn. Model provenance as one `source_id` FK to a unified `source` table (raw_message | document | manual_entry | evidence) so its UNIQUE has no NULLs. Add a test that a second link for the same row raises.
- **Defence:** "resolve() enforces one-to-one in Python." **Rebuttal:** then the database should agree. A constraint costs nothing and catches regressions that a test suite without money tests (C6) won't.

### C14. Dimension natural keys are free-text names, weaker than keys the data already has
- **Severity:** major
- **Violates:** CLAUDE.md "strongest key"; SCHEMA principle 2 ("no free-text … strings").
- **Evidence:** `instrument` UNIQUE(`name`), with ISIN only indexed (SCHEMA.md:95). Fund renames, or two plans whose names normalise the same way, collide, while one ISIN can still get two rows. `merchant` UNIQUE(`name`) with `kind` person: two different people with the same name merge into one counterparty. `category` UNIQUE(`name`) across both levels and both kinds collides with the taxonomy the data agent ships: `taxonomy.py:25` has a group "Other income" containing a category "Other income", so seeding the tree either fails or merges the parent into its child.
- **Remedy:** `instrument` unique on ISIN when present (`UNIQUE(isin) WHERE isin IS NOT NULL`), name only as a fallback alias. `merchant` unique on (kind, vpa) or (kind, normalised name, account scope) for people. `category` unique on (parent_id, name), with groups and categories in separate namespaces. Add a test that seeds the default taxonomy.
- **Defence:** "Names are what config refers to." **Rebuttal:** config can keep referring by name through the alias tables you already designed. Identity should not depend on spelling.

### C15. Card-settlement links will cover a minority of payments, so card cycles will read "unpaid"
- **Severity:** major
- **Violates:** money correctness; CLAUDE.md "validate against independent truth".
- **Evidence:** SCHEMA §4 `card_settlement`: same amount, card credit 0..5 days after the bank debit. §2 / `v_card_cycles`: "paid amount/date = card_settlement links within the cycle". `store.account_flow` computes `settled` from `link_kind='card_settlement'`. Measured on the live DB: of 81 bank-side card-payment debits, **33 (41%)** have a same-amount card credit within 0..5 days. Many cards pay through apps, or have no card-side alert at all (94 card credits vs 210 card-payment debits). So most cycles would show `unpaid` or `partial`, and "overdue" alerts would fire falsely.
- **Remedy:** derive `paid` from card-side credits of kind `card_payment` posted within the cycle, plus the next statement's "payments received" line, which is authoritative. Treat the bank-side link as enrichment ("paid from which account"), not as the source of paid status. Show link coverage (linked / eligible) in Health.
- **Defence:** "Links make the model elegant." **Rebuttal:** the model should be built for the data as it is. A rule that fails on 59% of real rows needs a fallback before it carries a status.

### C16. No cut-over, rollback or acceptance plan for moving the live system to v3
- **Severity:** major
- **Violates:** CLAUDE.md validation rule; operational safety with a live watcher (3 s) and tick (5 min).
- **Evidence:** SCHEMA.md:5 mentions `migrate <old.db> <new.db>` in one line. There is no word on: holding `pipeline_lock` during migration (`core/lock.py` exists, while `cli.py` INGEST omits `live`, `snapshot` and `history`, which also write); messages that arrive while it runs; how the server, watcher and tick switch DB together; what is compared before the switch; how to roll back. The launchd services keep running the old code until `install-services.sh` restarts them (see C21).
- **Remedy:** write a 10-line runbook in SCHEMA.md. (1) Stop watch and tick, or take the lock. (2) `migrate` into a new file. (3) Run `finboard verify` (C6) on both DBs and compare: units per instrument, bank balances, card dues and monthly income/spend within ₹1; every difference must be explained. (4) Switch `FINBOARD_DB` in all plists and restart together. (5) Keep the v2 file read-only for rollback. Make every writer job take the lock.
- **Defence:** "It's a personal tool and can be re-run." **Rebuttal:** raw SMS can't be re-fetched after a Messages purge, and a migration racing the watcher can lose them from `raw_message`.

### C17. SMS identity uses the Messages ROWID, which is not stable
- **Severity:** major
- **Violates:** req 6 (idempotent, deterministic); "strongest key" for messages.
- **Evidence:** SCHEMA.md:79 `ref` = "`sms:<rowid>`". `sources/sms.py:102-128` captures by `m.ROWID`, and `watch.sms_pending` compares `MAX(ROWID) > state.sms_last_rowid`. When chat.db is rebuilt (new Mac, Messages in iCloud resync, restore), ROWIDs restart below the cursor. The watcher then sees nothing new and **stops ingesting silently**, and later ROWIDs collide with old refs, so `capture` treats new messages as already seen.
- **Remedy:** key on `message.guid` (globally unique), keep ROWID only as a cursor hint, and detect a cursor reset (`MAX(ROWID) < cursor`) by rescanning by guid and raising a Health warning.
- **Defence:** "ROWIDs have been stable on this machine." **Rebuttal:** "code is for everyone". A new user migrating Macs is the common case, and the failure is silent.

### C18. `owner = family` exists but no metric says what it means
- **Severity:** minor
- **Violates:** req 4 (simple, explicit relationships); "config is for one person".
- **Evidence:** `account.owner` (`self`/`family`) is in SCHEMA.md:93 and in `v_ledger`, but `v_holdings`, `v_balances`, `v_networth_daily`, `v_cashflow_monthly` and DATA_PLAN.md don't say whether family accounts count in net worth, spend or income.
- **Remedy:** a rule in SCHEMA §5 and DATA_PLAN: family accounts are excluded from my net worth and cash flow by default, transfers to them count as "Family support", and an `include_family` query parameter shows the household view.

### C19. Timestamps: naive local time, mixed precision, compared as strings
- **Severity:** minor
- **Violates:** deterministic ordering; correctness of balance roll-forward.
- **Evidence:** 961 of 5,299 v2 txns (18%) and 112 of 2,279 balance anchors have microsecond timestamps (26 chars); the rest have 19. Roll-forward uses `ts > anchor_ts` string comparison (`store.account_flow`). SMS and Gmail are converted to naive local time (`sms.py:73`, `gmail.py:163`), so a laptop in another time zone shifts dates and month boundaries. SCHEMA says "local time" with no CHECK.
- **Remedy:** normalise to `YYYY-MM-DDTHH:MM:SS` in Asia/Kolkata (Indian institutions' clock, configurable) at capture, and add `CHECK (length(ts)=19)`. Document that date-only statement lines sort at 00:00:00, and that an anchor's own same-day lines are resolved with `balance_after` where present.

### C20. Partial refunds can't be represented
- **Severity:** minor
- **Evidence:** SCHEMA §4 `refund`: amount ≤ original, one-to-one. `v_ledger` exposes one `link_kind/linked_txn_id` per row. A debit refunded in two parts (common with marketplace orders) can link only one refund. The second stays unlinked, though it still nets against spend by kind.
- **Remedy:** allow many-to-one for `refund` only, with the constraint "sum of refunds ≤ original", and expose `refunded_p` on the debit instead of a single link column.

---

## CROSS-CUTTING

### C21. The live dashboard is broken right now, and a restart breaks the API too
- **Severity:** critical (needs an urgent ruling)
- **Violates:** operational safety; req 5 (cut-over).
- **Evidence:** `com.finboard.server` (pid started 05:59) runs the *old* code, which serves the `frontend/` root. `frontend/index.html` is now the Vite shell (`<script type="module" src="/src/main.tsx">`). `curl /src/main.tsx` returns `200 application/octet-stream`, so the browser shows an empty `#root`: a **blank page today**. `frontend/dist/` does not exist. If the server restarts (crash, reboot, or the `install-services.sh` that CLAUDE.md says to re-run after code changes), the new `server.py` returns 503 for `/` and fails `/api/all`, because `server.py:11,37` calls `cashflow.compute(con)`, which the rewritten cashflow.py no longer defines. `server.py:17` claims "scripts/setup.sh does it [npm run build]", but setup.sh runs `npm ci` only in `automation/`. README still says "no build step". The legacy UI was moved to `frontend/legacy/` and is not served anywhere, so there is no fallback.
- **Remedy:** immediately serve `frontend/legacy/` at `/` until `dist/` exists and the new API is wired. Restore a working `/api/all` (or keep the old cashflow entry point) until the new endpoints land. Add `npm ci && npm run build` to setup.sh and install-services.sh. Add a test that imports `server.build` against a fixture DB. Rule for all agents: never replace a file the running launchd server serves without a built replacement in place.
- **Defence:** "It's in-progress work; nobody promised the live system during the rebuild." **Rebuttal:** the services are installed and always on, and CLAUDE.md tells agents to restart them after changes. The user is looking at a blank page now, and a 5-line fallback avoids it.

### C22. The API is readable by attacker web pages (CORS prefix check, no Host check)
- **Severity:** critical (needs an urgent ruling)
- **Violates:** req 6 (local-only, private); README "binds to 127.0.0.1 only" is necessary but not sufficient.
- **Evidence:** `server.py:65-71` allows any Origin that `startswith(("http://127.0.0.1", "http://localhost"))`. Verified against the running server: `Origin: http://localhost.attacker.example` gets `Access-Control-Allow-Origin: http://localhost.attacker.example`. Any public site served from a hostname beginning `localhost.` can therefore `fetch("http://127.0.0.1:8765/api/all")` from the user's browser and read the whole financial snapshot. The server also accepts any `Host` header (`Host: rebind.attacker.example` → 200), which leaves DNS rebinding open even without CORS.
- **Remedy:** delete the CORS hook. The Vite dev proxy (`vite.config.ts`) makes it unnecessary. Add a `before_request` that rejects any Host other than `127.0.0.1:<port>` or `localhost:<port>`. Optionally require a per-install random token, written to `data/` and injected into index.html, on `/api/*`. Add tests for both.
- **Defence:** "It's localhost; the threat model is the user's own machine." **Rebuttal:** the browser is the attack surface. Both the verified prefix bypass and DNS rebinding come from remote pages, not local users.

### C23. No API contract exists, so the three agents build against three different shapes
- **Severity:** critical
- **Violates:** req 5 ("one fresh /api contract"); maintainability (typed contracts).
- **Evidence:** `frontend/src/api/http.ts` and `source.ts` say they will use "docs/API.md, owned by the data/analytics workstream". **docs/API.md does not exist**, and DATA_PLAN.md is titled "…metrics, API" but contains only §1. `types.ts:1` says "Fields mirror analytics/portfolio.py and analytics/cashflow.py", meaning the v2 `cashflow.compute` output (`categories`, `top_merchants`, `recurring{months}`, `this_month`), which the rewritten cashflow.py no longer produces. `cashflow.py:3` cites "docs/DATA_PLAN.md section 4", which doesn't exist. `store.py` requests six views SCHEMA doesn't define (C5). The server still exposes only `/api/all` and `/api/health`. Types are hand-written on both sides, so any drift shows up only at runtime.
- **Remedy:** order the data agent to publish docs/API.md now, with endpoints, query grammar (period, filters, levels), response schemas, error shape and ids (per C12/C27). Define responses once in Python (pydantic or TypedDict + JSON Schema), generate `frontend/src/api/types.gen.ts` from them in the build, and add contract tests that validate every endpoint's response against the schema on a synthetic DB. The UI's mock must also validate against the same schema.
- **Defence:** "The UI is mock-first so it isn't blocked." **Rebuttal:** mock-first is fine only when the mock follows a contract. Here it follows an obsolete one, so every screen will need rework once the API lands.

### C24. Every derived metric has two planned implementations that will disagree
- **Severity:** major
- **Violates:** req 4 ("talk to each other in a simple way"); "derived data idempotent" (one definition).
- **Evidence:**

  | metric | SCHEMA view/table | analytics module |
  |---|---|---|
  | net worth per day | `v_networth_daily` | `portfolio.history` (split-adjustment undone, anchored to fills) |
  | month coverage | `v_month_coverage` | `cashflow.completeness` (global median) |
  | monthly cash flow | `v_cashflow_monthly` | `cashflow.monthly` |
  | recurring | `recurring` table + `txn.recurring_id` | `recurring.detect` (merchant_key clustering) |
  | holdings and cost | `v_holdings.net_invested` ("buys - sells at cost") | FIFO in `portfolio.replay` |
  | category groups | `category.parent_id` re-parented from config | `taxonomy.SPEND_GROUPS` + `_merge_groups` |

  `v_networth_daily` as a *view* means carrying prices forward for ~77 instruments over ~2,400 days on every read. A view can't express FIFO or split adjustment, so its `cost` will differ from the Investments page. "Sells at cost" also needs FIFO, which SCHEMA leaves to analytics, so that column is undefined as written.
- **Remedy:** one owner per metric. Proposed split: the schema owns *facts and links* (ledger, `internal`, `kind`, category tree, coverage counts, which are cheap and set-based). Analytics owns *valuation and statistics* (FIFO, XIRR, net-worth series, recurring) and writes results into materialised derived tables during resolve/snapshot (e.g. `networth_daily`, `recurring`), which the API reads. Drop the duplicate in each row of the table above.
- **Defence:** "Views make ad-hoc SQL easy." **Rebuttal:** keep views for facts. Two definitions of net worth and recurring are how numbers on two pages stop matching.

### C25. No invariant ties `kind` to account type and direction; real spend is already miscounted
- **Severity:** major
- **Violates:** money correctness (double counting and omission); CLAUDE.md validation rule.
- **Evidence:** live DB: 129 card-account **debits** (6.9% of 1,881 card debits) carry `kind='card_payment'`. These are purchases paid "via" a payments app or UPI-on-credit-card wording, and because card_payment is excluded from spend, they are **missing from spending**. Six more card debits carry `kind='investment'`. SCHEMA lists `kind` values but no allowed (account type, direction, kind) matrix. Every analytic (cashflow docstring, `hierarchy.spend_value`, `v_spending`) trusts `kind` blindly.
- **Remedy:** encode the matrix as a CHECK or a resolve assertion. For example, card debit ∈ {spend, investment (only with a link), fee}; card credit ∈ {refund, card_payment, income/cashback}; bank card_payment only as debit. Report violations in Health. Fix the classifier rule that lets a payments-app keyword override account type and direction, and add synthetic tests in two issuers' wordings.
- **Defence:** "That's a parser bug, not a plan bug." **Rebuttal:** the plans made `kind` the single switch for every total and added no guard. The invariant would have caught this on day one.

### C26. Readers see half-resolved state
- **Severity:** major
- **Violates:** "derived data idempotent" (the observable state must be consistent); req 6.
- **Evidence:** `pipeline.resolve` runs about 11 steps, and the steps commit independently (`reconcile.py:295`, `statements.py:273`, `authority.py:42,152,163`, `ingest.py:108,281,304,315,365,402,488,522`, then `pipeline.py:105`). Between steps the ledger is temporarily missing rows (e.g. authority removes alert trades before SIP inference re-adds inferred ones). `server.build()` can run in that window and cache the torn snapshot for 30 s. The watcher now triggers resolve after every relevant SMS or mail, so the window opens far more often than every 5 minutes. v3's "empty facts + ledger and recompute" makes the window the whole rebuild.
- **Remedy:** run resolve as one transaction (`BEGIN IMMEDIATE … COMMIT`) with inner steps using SAVEPOINTs and no commits. WAL then gives readers the old snapshot until commit. Bump a `ledger_version` in the same transaction (feeds C4). Add a test that a reader connection sees either the before or the after totals, never a mixture.
- **Defence:** "resolve takes 2.5 s, so the window is tiny." **Rebuttal:** tiny windows hit by a 30-second cache and a watcher firing on every message become user-visible flickers in net worth.

### C27. Cross-layer identity uses display names (URLs, filters, config)
- **Severity:** major
- **Violates:** req 4; SCHEMA principle 6; "config is for one person" (config must survive renames).
- **Evidence:** DESIGN.md IA: `/accounts/:name`, `?holding=X` (asset name), `?platform=X`. `frame.py` and `hierarchy.py` drill-down `filters` use category/group/merchant **names**, and merchants are the 40-char upper-cased truncation `merchant_label`, which makes two merchants that share a 40-char prefix the same. Config `analytics.card_limits` is keyed by account display name (`taxonomy.py:44`, DATA_PLAN §1.5). SCHEMA meanwhile provides `account.key`, `account_id`, `merchant_id`, `instrument_id`, `category_id`, and C12 adds ledger uids.
- **Remedy:** URLs and filters carry stable keys (`account.key` such as `card:issuer:1234`, `instrument` ISIN/key, `merchant_id`, `category_id`), and the API returns `{id, key, label}` for every dimension value. Config references use `account.key` (or a last4 + institution rule) and fall back to display names only through `account_alias`.
- **Defence:** "Names are human-readable in URLs." **Rebuttal:** keys like `card:issuer:1234` are readable too, and they don't break when a parser changes how it formats a display name.

---

## Ranking: top 5 charges

1. **C22: CORS prefix bypass and DNS rebinding expose all financial data to remote pages.** Verified on the running server. Fix today.
2. **C21: the live UI is blank now, and a restart also breaks `/api/all`.** Restore the legacy UI and a working API until cut-over.
3. **C23: no API contract.** Three agents are building against three shapes. Publish API.md, generate types, add contract tests.
4. **C12: unstable ledger ids** undermine links, provenance, drawers and URLs, the core of "data talks to each other".
5. **C24 (with C25): two implementations per metric, and no `kind` invariant.** Numbers will disagree across pages, and 6.9% of card debits are already missing from spend.

Tally: 27 charges. Critical 4 (C12, C21, C22, C23); major 18 (C1, C2, C4, C5, C6, C7, C8, C9, C11, C13, C14, C15, C16,
C17, C24, C25, C26, C27); minor 5 (C3, C10, C18, C19, C20).
