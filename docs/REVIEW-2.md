# Review, round 2: remedies verified, and charges against the integrated system

Scope: the milestone of API contract + v3 migrate/verify + UI on generated types, judged against docs/RULINGS.md.

How I tested:
- Ran everything on **scratch copies** only: `sqlite3 .backup`, then `python -m finboard.v3 migrate … --seed` (22.8 s),
  `verify`, `compare` and a standalone `resolve` (6.0 s).
- Served the API on scratch ports (v3 copy and v2 copy) and called all 21 endpoints.
- Built the UI with `vite build --outDir <scratch>` and ran `vite preview` against the scratch API.
- Ran `console-errors.mjs`, `screenshot.mjs` (desktop and phone, real and `?data=mock`), `pytest` (199 passed), `tsc`,
  `vitest` (3 passed) and `validate-mock` (22/22).

I did not touch port 8765, launchd, `data/finance.db` (except `.backup`), `frontend/dist` or Keychain. No personal
values are quoted; figures are counts and percentages.

## Summary

Most of the round-1 orders were carried out well:
- the Host guard and no-CORS;
- a pydantic contract with generated types and contract tests;
- uniqueness constraints that really enforce one-to-one matching;
- a single-transaction resolve;
- paise-exact trees;
- the kind invariant (0 violations);
- a real TreeTable;
- a production build that cannot default to mock.

Running the parts together still exposes four problems that the unit tests cannot see:
1. **The cut-over runbook cannot be executed as written, and following it breaks the dashboard (N1).**
2. **The materialised net-worth history contains a phantom one-day jump of about 12% from an EPF valuation bug.** That
   jump feeds the Overview's 30-day figure (N2).
3. **Most of `verify` is circular**: it checks the ledger against the same documents the resolve step forced it to
   match (N3).
4. **Ledger uids are still order-dependent, and the SMS identity fix leaves a silent-drop path** (C12 and C17).

**I object to cut-over until the six conditions at the end are met.**

---

## A. Verdicts on round-1 charges

| # | Verdict | Evidence |
|---|---|---|
| C1 mock default | **REMEDIED** | `source.ts` `chooseSource` (production → http). `scripts/check-dist.mjs` runs in `npm run build`. A persistent "Demo data, not yours" banner (`AppShell.tsx:78`) appears in the mock screenshot. Nothing is stored in sessionStorage. |
| C2 hierarchy | **REMEDIED** | `components/TreeTable.tsx`, with the open path held in the URL (`?path=`). Used in Cash flow (spending and income) and Investments (net worth class → platform → holding). |
| C3 IA | **REMEDIED** | One `Ledger` component embedded in Activity, AccountDetail and Cash flow. "Cards & loans" section in `Accounts.tsx:36`. `card_due` is the first attention item. (Overwhelm remains: N9.) |
| C4 freshness | **PARTIAL** | `/api/version` is polled every 7 s (`DataContext.tsx:18`), hatched partial months exist, and per-account "as of" is shown. But `oldest_feed` compares a date to datetimes, so it is **always "prices"** (N8). |
| C5 silent degradation | **REMEDIED** | `server.py` `guard()` calls `store.missing()` on every request. On a v2 copy, `/api/overview` returns 503 with the missing list. Tests `test_incomplete_schema_is_503_with_missing_list` and `test_every_store_function_runs_on_a_fresh_v3_db`. |
| C6 tests + verify | **PARTIAL** | `test_analytics.py` (24 tests: periods, XIRR known values, formulas, union XIRR) and `verify` exist, and Health shows the results. But 3 of the 5 verify checks are tautological (N3). |
| C7 completeness | **REMEDIED** | `MonthRow.status/gaps` and `test_one_silent_account_marks_the_month`. On the real copy the 12-month cash-flow chart hatches gap months. |
| C8 XIRR | **REMEDIED** | A "Closed positions" child per platform, the `xirr_basis/annualised/xirr_reliable` fields, and `test_levels_reconcile_and_xirr_is_union_of_children`. |
| C9 stale accounts | **REMEDIED** | `test_stale_balances_stay_in_totals_until_closed`. On the real copy, stale bank accounts stay in "Cash in bank" with a badge. |
| C10 paise | **REMEDIED** | Spending and income trees on the real copy: **0** nodes where `value_p` differs from the sum of its children. The net-worth tree has no `value_p`, but its float sums reconcile to within ₹1. |
| C11 status / no branching | **REMEDIED** | SCHEMA.md says "in progress". `python -m finboard.v3` is its own entry point, and no `is_v3` branch exists in v2 modules. The temporary shims (`v3_capture` monkeypatching `pipeline.capture/process`) are listed for removal in §9.7. |
| C12 stable ids | **PARTIAL** | The uids are deterministic (`v3/ids.py`) and `test_one_new_message_changes_no_other_uid` passes. But the uid hashes the **primary source key**, not the network reference the ruling ordered (`cash.py:37`), and the primary is whichever fact has the lowest `txn_fact.id`. Live, that is capture order: the watcher takes SMS within 3 s and mail within 30 s. After a rebuild it is `received` order. In the migrated DB, the email is primary in **21 of 32** cross-channel duplicate pairs (11 with an earlier email timestamp, 10 tied and broken by ref order). The live watcher would have made the SMS primary in those pairs, so the **next rebuild changes their uids**. `ids.uid` also numbers identical keys "#1, #2 in processing order". Resolve still deletes every ledger table and reinserts (`v3/pipeline.py:98-99`) instead of upserting. |
| C13 constraints | **REMEDIED** | Partial unique indexes `link_one_txn`, `link_one_other` (refund excepted), `link_one_trade`, `txn_acct_ref`, and one `source` table. Test `test_a_second_link_for_the_same_row_raises`. |
| C14 natural keys | **REMEDIED for instrument, merchant, category** | `instrument_isin` is unique where present; `merchant.key` is `vpa:`/`name:`; `category_parent_name`; `test_default_taxonomy_seeds_cleanly`. The same weakness now shows up in **account** keys (N4). |
| C15 card paid | **REMEDIED** | `v_card_cycles` sums card-side card_payment credits; the link only feeds `paid_from`. Statuses on the real copy: 85 paid, 6 partial, 8 unknown, 1 open. The "next statement's payments line" part of the order is not used (acceptable). |
| C16 runbook + locks | **REMEDY INTRODUCED NEW DEFECT** | The runbook exists (SCHEMA §9) but cannot be executed as written (N1). Every writer job now holds the global lock, including `live` and `history` (`v3/jobs.py` `run`), which starves the watcher during network fetches (N7). |
| C17 SMS identity | **REMEDY INTRODUCED NEW DEFECT** | New captures are keyed on guid and a cursor reset is detected (`sms.py:116-119`). But migrate kept **3,137** legacy `sms:<rowid>` refs, and `_known()` (`sms.py:83-86`) treats any message whose ROWID equals a legacy ref as already captured. After a chat.db rebuild (the case this ruling exists for), new SMS whose restarted ROWIDs collide with legacy refs are **silently skipped**. `sms_cursor_reset` is written to state, but no API or Health view reads it. |
| C18 household | **REMEDIED** | `account.included`, `include_family=1` on every endpoint, `test_family_accounts_excluded_by_default`, and a footer toggle. |
| C19 timestamps | **REMEDIED** | `CHECK (length(ts)=19 AND GLOB …)` on `raw_message`, `txn_fact` and `txn`. Capture converts with `institution_tz()`. (`timezone` is not documented in config.example.json.) |
| C20 partial refunds | **REMEDIED** | The refund exemption in `link_one_other`, `refunded` on Txn, and `test_partial_refunds_many_to_one`. |
| C21 live UI | **REMEDIED in code** | On a v2 copy, `/` serves the legacy UI and `/api/all` returns 200 (0.7 s). Tests `test_legacy_all_serves_v2_database` and `test_v2_database_gets_the_legacy_ui_even_with_a_build`. The same fallback breaks the UI on a v3 database (N1). |
| C22 CORS/Host | **REMEDIED in code; live status unverified** | On a scratch port, a forged Origin gets no ACAO header, and Host values `rebind.attacker.example`, a bare `127.0.0.1` and `localhost.:port` all get 400. POST gets 405. Tests `test_foreign_host_headers_are_rejected` and `test_loopback_hosts_allowed_and_no_cors`. **But the live `finboard.api.server` process started at 06:32, while `server.py` was last modified at 22:02**, so the live server runs older code. I was told not to touch :8765, so the judge should confirm the live process has the guard (the two curl commands in N10) and restart it. |
| C23 contract | **PARTIAL** | `api/schemas.py` produces `types.gen.ts`; `test_every_endpoint_matches_its_schema`, `test_schema_rejects_drift` and `validate-mock` pass, and the UI builds only on generated types. But the contract still has **29 untyped holes** (`Record<string, unknown>` or `[extra: string]: unknown`), for example `Holding.holding`, `Returns.total`, `Recurring.summary`, all of `System.*`, `Tax.*` rows, `Metric.value/inputs` and `NetworthNode` extras. The UI reads them through **51** untyped `field()/num()/str()` calls. "Unknown fields are rejected" does not hold for models that carry an index signature. |
| C24 one owner per metric | **PARTIAL** | `networth_daily` and `recurring_stream` are materialised, `v_networth_daily` is now `SELECT * FROM networth_daily`, and `v_cashflow_monthly` is gone. But the category tree is still defined twice as identical literals: `v3/schema.py:598` `GROUPS` and `analytics/taxonomy.py:12` `SPEND_GROUPS/INCOME_GROUPS`. The config re-grouping logic is also implemented twice (`v3/entities.py:246` and `taxonomy._merge_groups`). `analytics/portfolio.py` and `analytics/legacy_v2/portfolio.py` coexist until cut-over (accepted). |
| C25 kind invariant | **REMEDIED** | `v_kind_violations` returns 0 rows on the real copy. Card debits are all spend (1,877) or investment (6), and the v2 copy also has 0 card-debit card_payments. Test `test_card_debit_is_never_a_card_payment`. (The matrix allows card-debit `investment` without requiring a link; minor.) |
| C26 torn reads | **REMEDIED** | `resolve` runs inside `transaction(con)` with SAVEPOINT steps and bumps `ledger_version` in the same transaction. I held a reader transaction open across a full resolve: it kept seeing the pre-resolve row count, and the WAL grew 4.2 MB. Test `test_reader_never_sees_a_half_resolved_ledger`. |
| C27 stable keys | **REMEDIED** | `Ref {key,label}` everywhere, `/accounts/:key`, `?instrument=<ISIN key>`, and tree filters carry ids. |

Tally: 18 remedied (counting C14, C21 and C22 with the caveats above), 5 partial (C4, C6, C12, C23, C24), 0 not
remedied, 2 remedy-introduced defects (C16, C17).

---

## B. New charges

### N1. The cut-over runbook cannot work, and following it breaks the dashboard
- **Severity:** critical (blocks cut-over)
- **Violates:** RULINGS C16, C21 standing rule ("never replace what the running server serves without a working replacement").
- **Evidence:**
  1. SCHEMA §9 step 5 says to "change the program arguments … in every plist … Re-run `scripts/install-services.sh`". That script **regenerates every plist from `deploy/launchd/*.plist.template`** (`install-services.sh`, the `sed … > ~/Library/LaunchAgents/$n.plist` loop). The templates hard-code `-m finboard <job>` and set no `FINBOARD_DB`. Step 5 therefore overwrites its own edits and restarts all four services on **v2 code against `finance.db`**.
  2. No step builds `frontend/dist`, and `setup.sh` deliberately does not build it. On a v3 database without a build, `server._web()` falls back to `frontend/legacy`, whose only call (`/api/all`) returns **410** on v3. Verified on the scratch v3 server with `console-errors.mjs`: `410 (GONE)`, then `PAGEERROR … reading 'latest_price_date'` repeated. That is the round-1 blank-page failure again.
  3. Step 6 (rollback) runs the same script, so it only works by accident. Its text says v2 "reads the read-only `finance.v2-final.db`", but v2 writes and cannot run against a `chmod a-w` file.
  4. Step 4 asks for agreement "within ₹1" but has no automated gate. `compare` prints percentages (for example a credit-sum difference of +2.3%) for a human to judge.
- **Remedy:**
  - Make the stack a template parameter: `install-services.sh --stack v3 --db data/finboard.db` renders `-m finboard.v3 <job>` and `FINBOARD_DB` into every plist.
  - Add to the runbook, **before** the switch: `npm ci && npm run build` (dist), then `console-errors.mjs` and `screenshot.mjs` against a scratch preview served on the migrated file.
  - After the switch: curl `/api/version` with a bad Host (expect 400) and `/` (expect the new app shell).
  - On a v3 database without a build, `_web()` should serve a static "UI not built: run …" page, never the legacy UI.
  - Give `compare` and `verify` a non-zero exit status on unexplained differences.
- **Defence:** "The operator will edit the plists by hand." **Rebuttal:** the runbook tells the operator to run the script that erases those edits. A runbook that only works when someone ignores a step is not a runbook.

### N2. EPF valuation takes the latest passbook of *any* member: a phantom 12% one-day jump in net-worth history
- **Severity:** major (money correctness)
- **Violates:** CLAUDE.md "validate money logic against independent truth"; DESIGN principle 3.
- **Evidence:**
  - `portfolio.py:5,194,253,457,473` value EPF from the "latest dated value (v_valuations)". `valuation` rows carry one member ID each in `detail`.
  - On the real copy, a passbook for a **second, closed member ID** (balance 0) dated 2026-09-07 is newer than the active member's passbook dated 2026-08-12. From 09-07 to 11-11, EPF in `networth_daily` therefore falls to **0.9%** of investments. When the active member's 2026-11-12 passbook arrives, it jumps to **12.1%**, an **11.7% single-day rise in total net worth**.
  - `/api/overview` `investments_change_30d` is about 20% of investments, while `contributions_30d` explains only a small fraction of that, so the hero line "30 days +…" is mostly this artifact.
  - The same rule applied *live* between those dates would have shown EPF near zero.
  - `verify.networth_today` compares only today's row, so it passes.
- **Remedy:**
  - Value EPF, NPS and PPF as the sum over accounts/members of each one's latest valuation plus contributions since. A zero-balance passbook of a transferred member closes that member, not the instrument.
  - Add a verify check that flags any day-on-day change in `networth_daily` above X% that is not explained by contributions or price moves.
  - Add a synthetic test with two members.
- **Defence:** "EPF valuation sources are messy." **Rebuttal:** exactly. The data already carries the member ID, and a one-line `GROUP BY member` removes a 12% fake move.

### N3. `verify` mostly proves that resolve did what it was told
- **Severity:** major
- **Violates:** RULINGS C6 ("independent truth"); CLAUDE.md validation rule.
- **Evidence:**
  - `demat_vs_depository` (30/0) compares stocks to the latest depository CAS *after* `invest.depository()` (`v3/invest.py:263-288`) has adjusted the ledger to that same CAS (`cas_adjust` trades exist).
  - `mf_units_vs_cas` (13/0) checks the window in which the registrar CAS is authoritative and the ledger "is exactly" the CAS.
  - `bank_rollforward` (295/0) runs between consecutive `balance` rows of kind `statement`. On the real copy those are **297 per-line balances from one bank-statement document on 2 accounts**, and inside that window the ledger *is* the statement lines. The check passes by construction; the third bank account and every alert-only period are not checked at all.
  - Meanwhile **1,471 alert-sourced balance anchors** go unused, although they are the independent test of the alert-built ledger. `accounts.py` even computes `anchor.error`, and verify ignores it.
- **Remedy:** make verify measure disagreement *before* correction:
  - provisional (alert/evidence) units vs the CAS at its date, and the number and size of `cas_adjust` corrections;
  - alert-period roll-forward error vs the next alert balance per account (median, p90, and count above ₹1);
  - per-account statement coverage (months covered / months active).
  Keep the current checks as "consistency" checks, separate from "independent truth", and gate cut-over on the latter.
- **Defence:** "The authoritative documents are the truth, so matching them is the goal." **Rebuttal:** the matching is the goal of resolve. Verify should find where resolve had to force a match, and how far the alert-built ledger drifts where no document exists. Right now a regression in the alert parsers would leave every check green.

### N4. Account identity splits on institution spelling, and unconfirmed accounts count as mine
- **Severity:** major
- **Violates:** RULINGS C14 (strongest key) and C27; CLAUDE.md "which accounts are theirs goes in config".
- **Evidence:**
  - `account.key` embeds the parser's institution label (`card:<issuer label>:<last4>`).
  - On the real copy, **one card exists as two accounts with the same display label**: one has 9 statement cycles and no transactions, the other has 3 transactions and no cycles. The Overview's Accounts table lists that label twice (one row "no statement yet"), and its dues and billed figures are split across the two.
  - **Three bank accounts share one last4**, and **two share the main account's last4** under another bank's name (SCHEMA §10 calls these "likely misattributions, reported to MAIN").
  - In total, 8 bank/card accounts with 0-5 rows each were created automatically from single alerts. All have `owner=self, included=1`, so they enter cash flow: 0.8% of income and 0.24% of spend today. Each new misparse silently adds another "account" to net worth.
- **Remedy:**
  - Key accounts on (type, canonical institution id via `institution_alias`, last4).
  - An account first seen in an alert is `included=0, status='unconfirmed'` until config `primary_accounts`/`accounts` or a statement confirms it. Health lists unconfirmed accounts with their row counts.
  - Add a test with the same card under two issuer spellings.
- **Defence:** "The parsers will be fixed upstream." **Rebuttal:** they will regress again. A data model whose identity depends on spelling cannot satisfy "data talks to each other", and ownership is config's job, not the parser's.

### N5. Refunds are not attributed, so category spend is overstated
- **Severity:** major (data depth)
- **Violates:** req 3 (meaningful hierarchy); money presentation.
- **Evidence:**
  - Refunds are **11.6% of gross spend** on the real copy, but only **17 of 221** are linked to their original debit (`verify.link_coverage`).
  - API.md: "refunds form a negative `Refunds` group". Category nodes, category budgets (`budget_used`) and the "unusual spend" detector all work on **gross** category spend. A returned purchase therefore shows in full under its category and again, negated, under Refunds.
  - On the real 12-month tree, Refunds is −3.8% of net spend.
- **Remedy:** a linked refund nets into its original's category and merchant node. Unlinked refunds stay in Refunds, with the linked/unlinked share shown. Improve refund linking (same merchant id or VPA, amount ≤ original, ≤ 90 days).
- **Defence:** "The net total is right." **Rebuttal:** the hierarchy exists to show *where* money went, and per-category budgets are judged on gross.

### N6. The spending tree is dominated by unclassified buckets, and the fix isn't reachable from the UI
- **Severity:** major (UX, req 3)
- **Evidence:**
  - On the real 12-month spending tree, "People & family" (mostly UPI P2P) is **32.6%** and "Unclassified" **26.2%**: about 59% of spend sits in non-informative buckets, and **76%** of spend rows are Other/Uncategorised/Paid-to-people/Wallets.
  - The API has `/api/review/uncategorised`, which returns a `suggested_rule` per merchant. **The UI never calls it**: `source.ts` has no method for it, nor for `/api/investments/contributions` or `/sips`.
  - The `categorise` attention item has nowhere useful to land.
  - A merchant labelled with a generic phrase ("card transaction") appears in "unusual spend" items, as if it were a merchant.
- **Remedy:**
  - Add a "Review" view (from the Unclassified node and from Health) listing the biggest unclassified merchants, each with its suggested rule as a copyable config snippet. Optionally add a local POST that appends the rule to config.json and runs a resolve.
  - Treat generic descriptors as "unknown merchant" rather than as merchants.
- **Defence:** "Categorisation is a data problem." **Rebuttal:** the backend already solved the hard part (ranking and suggesting rules). Not exposing it leaves the user's main drill-down 59% opaque.

### N7. The global lock is held across network fetches, and every SMS triggers a full rebuild
- **Severity:** major (near-real-time, req 6)
- **Violates:** req 6; the purpose of the watcher.
- **Evidence:**
  - `v3/jobs.run` wraps *each* job, including `live` and `history` (network-bound), in `pipeline_lock()`.
  - v2 run logs for the last 3 days: `live` averaged 17 s with a **maximum of 465 s**; `mail` averaged 12 s with a **maximum of 604 s**. During those runs the watcher blocks.
  - Each finance SMS triggers `resolve`: measured at **6.0 s** on the real copy (SCHEMA §10 says 7.5 s, of which 4.5 s is `materialize`). It deletes and rebuilds every ledger table plus **2,413** `networth_daily` rows inside one write transaction, and writes about 4.2 MB of WAL. That happened 90 times on the live system today.
  - The lock file is `ROOT/data/.pipeline.lock`, regardless of `FINBOARD_DB`. Scratch `migrate`/`resolve` runs (as instructed for this review) blocked the live watcher for 23 s and 6 s.
- **Remedy:**
  - Fetch prices and mail outside the lock, and take it only for the DB write.
  - Debounce the watcher's resolve (coalesce triggers within ~15-30 s).
  - Materialise `networth_daily` incrementally from the earliest changed date, or after the ledger commit in its own short transaction.
  - Key the lock path on the DB file.
- **Defence:** "The ruling said every writer takes the lock." **Rebuttal:** it said every *writer*. A 465-second price fetch is not a write, and holding the lock through it defeats a watcher that polls every 3 seconds.

### N8. The freshness pill always blames prices, which hides a stalled mail or SMS feed
- **Severity:** minor
- **Violates:** RULINGS C4 ("pill shows the oldest critical feed").
- **Evidence:**
  - `server.py:188-193` takes `min()` over `{mail: "YYYY-MM-DDTHH:MM:SS", sms: same, prices: "YYYY-MM-DD"}`. A bare date always sorts first, so `oldest_feed` is `prices` even right after a price refresh.
  - The real-data UI shows "Prices 23 h ago" on a day when prices were fetched. A Gmail stall of several hours would never surface.
  - `latest_price_date` is also the MAX over all instruments, not the oldest held price.
- **Remedy:** normalise feeds to timestamps (record the price job's finish time). Judge each feed against its own expected cadence (SMS minutes, mail an hour, prices one trading day). Show the worst *relative* lag.

### N9. Overview and Cash flow are long and repeat themselves
- **Severity:** minor (req 2: not overwhelming)
- **Evidence:**
  - Overview full-page height is 3,449 px at desktop (about 3.4 screens) and about 4,990 CSS px on a 390 px phone (about 5.9 screens).
  - On real data, "Needs attention" has **18 items**: 1 due, 2 stale, 6 SIP warnings, 7 "unusual", 1 categorise, 1 gap. The first screen of it is mostly low-value "unusual" items.
  - Cash flow shows the group → category → merchant breakdown twice (the "Where it went" TreeTable and the "Explore spending" bar lists), and a third time as "Top merchants".
  - The savings-rate line ends in a spike for the in-progress month (mock: 100% on day 1).
- **Remedy:**
  - Attention: show warnings by default, collapse info items behind "Show all", and group SIP items into one ("6 SIPs missed this month").
  - Merge the explorer into the TreeTable (bar lists as the tree's alternative view), and drop the duplicate Top-merchants card.
  - Never plot ratio metrics for partial months (hatch or omit).

### N10. The live server runs code 15 hours older than the reviewed server.py
- **Severity:** major (urgent ruling)
- **Evidence:** `ps` shows the launchd `finboard.api.server` started at 06:32, while `server.py` was last modified at 22:02. The watcher started at 06:28 and runs the `sms.py`/`watch.py` code of that moment. What the live server serves cannot be inferred from the files I reviewed.
- **Remedy:** the judge (or MAIN) restarts `com.finboard.server` and confirms:
  - `curl -s -o /dev/null -w '%{http_code}' -H 'Host: rebind.example' http://127.0.0.1:8765/api/health` returns 400;
  - `curl -sD- -o /dev/null -H 'Origin: http://localhost.attacker.example' http://127.0.0.1:8765/api/health | grep -i access-control` prints nothing.

### N11. The mock passes the contract but not its meaning
- **Severity:** minor
- **Evidence:**
  - `validate-mock` checks shapes only (22/22 pass).
  - The mock emits group `Ref(null, null)` for uncategorised rows (`mock.ts:84`), so demo screenshots show a group literally named "none" in the tree, the explorer and the "By group" list. The backend never produces that.
  - The mock's Overview shows "Savings rate (this month)" where the backend shows "last complete month".
  - Screenshots and design review done on the mock therefore misrepresent the product.
- **Remedy:** generate the mock by running the real analytics over `backend/tests/synthetic.py`, exported as fixtures at build time, instead of a parallel TypeScript generator. Failing that, add semantic assertions (no null labels; metric ids identical to the backend's) to `validate-mock`.

---

## Ranking

1. **N1**: the runbook cannot execute, and following it reproduces the blank-UI failure.
2. **N2**: the EPF member bug creates a phantom 12% jump that feeds the headline 30-day figure.
3. **C17 (new defect)**: 3,137 legacy ROWID refs cause new SMS to be silently dropped after a chat.db reset.
4. **N3**: verify is circular, so the cut-over gate certifies nothing about the alert-built ledger.
5. **C12 (partial)**: uids depend on capture order (21/32 cross-channel pairs flip on rebuild) rather than the network reference.
6. **N4**: account identity splits on institution spelling, and unconfirmed accounts are included.
7. **N7**: the global lock is held across network jobs, and every SMS triggers a full rebuild.
8. **N10**: the live server runs stale code, so C22 is unverified live.
9. **N5 / N6**: unattributed refunds and the unreachable review queue.
10. **C23 (partial)**: 29 untyped contract holes and 51 untyped reads in the UI.

Counts: new charges 11, of which critical 1 (N1), major 7 (N2, N3, N4, N5, N6, N7, N10) and minor 3 (N8, N9, N11).

## Cut-over: I object, on these conditions

Cut-over may proceed once:
1. **N1** is fixed: plists rendered for v3 by the script; dist built and checked (`check-dist`, `console-errors`, screenshot) against the migrated file before the switch; Host/CORS and `/` checked after it; `_web()` never serves the legacy UI on a v3 database; rollback rewritten.
2. **N2** is fixed: EPF/NPS/PPF valued per member/account, plus a verify check for unexplained day-on-day jumps in `networth_daily`, passing on the migrated copy.
3. **C17** is fixed: during migrate, legacy `sms:<rowid>` refs are mapped to guids from chat.db (or `_known()` stops matching on the legacy rowid ref), and the cursor reset is shown on Health.
4. **C12** is fixed: uid keyed on (account key, network reference, direction) when a reference exists, and facts processed in a canonical order (received, ref) rather than capture order, with a test that live capture order and rebuild give identical uids.
5. **N4**: at minimum the split card is merged and alert-only accounts are excluded until confirmed. The canonical institution key can follow.
6. **N3**: verify reports at least the alert-period roll-forward error and the pre-correction CAS disagreement, and the runbook states the accepted thresholds.

Not required for cut-over (fix during the build): N5-N9, N11, C23's untyped holes, C24's duplicate taxonomy, and the
known card_cycle_identity gap (18/63).
