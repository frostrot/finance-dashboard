# Data plan: dimensions, hierarchies, metrics, API

Owner: the data/analytics workstream (`backend/finboard/analytics/`, `backend/finboard/api/`). Companion documents:
[API.md](API.md) (the contract), [SCHEMA.md](SCHEMA.md) (storage), [DESIGN.md](DESIGN.md) (UI),
[RULINGS.md](RULINGS.md) (binding review rulings referenced as C<n>).

This file holds no personal values: figures are shares, counts of shape or percentages measured on one real
installation.

## 1. What analytics needs from storage (delivered by schema v3)

Analytics reads storage only through `analytics/store.py`. Its `REQUIRED` map lists every view and column it reads;
the API checks it on every request and answers 503 with the missing list (C5).

| need | provided by |
|---|---|
| one row per real money movement, with account key/owner/included, kind, category + parent group, merchant id/key, rail, link kind, `internal`, `refunded_p`, paise | `v_ledger` |
| trades with instrument key, ISIN, platform key, owner, `estimated`, paise | `v_trades` |
| prices by instrument key | `v_prices` |
| EPF/NPS/PPF dated values | `v_valuations` |
| latest and historical balance anchors with `closed` / `included` | `v_balances`, `v_balance_history` |
| card cycles: statement date, due date, minimum due, limit, paid from card-side credits, `paid_from` | `v_card_cycles` (C15) |
| per-account month coverage (gap flag, statement coverage) | `v_month_coverage` (C7) |
| link coverage, kind-matrix violations, reconciliation, provenance, jobs, unparsed, sender coverage, documents | `v_link_coverage`, `v_kind_violations`, `v_reconciliation`, `v_provenance`, `v_jobs`, `v_unparsed`, `v_sender_coverage`, `v_documents` |
| analytics-owned derived tables, written by `analytics/materialize.py` inside resolve (C24) | `networth_daily` (daily value, FIFO cost, cumulative contributions, cash, cards, total, by class), `recurring_stream` + `recurring_member` |
| ledger version for cheap polling | `state.ledger_version` (bumped by resolve, C26) |

Configuration analytics reads (config.json; all optional, defaults in `analytics/taxonomy.py`):
`analytics.spend_groups`, `income_groups`, `essential_groups`, `payroll_classes` (default EPF),
`liquid_name_pattern`, `liquid_classes`, `emergency_fund_months` (6), `burn_months` (6), `rebalance_band` (0.05),
`card_due_days` (20; used only when a statement has no due date), `card_limits` (account key → limit, when
statements omit it), `closed_accounts` (account keys), `recurring_exclude_categories`, plus `target_allocation`,
`monthly_budget`, `epf_rate`, `ppf_rate` (`platforms` and `default_platform` are retired: platforms come from documents).

## 2. Research: what a great dashboard shows an Indian investor

Generic sources (product pages and personal-finance guides; see the end of this section) converge on:

| idea | adopted as |
|---|---|
| Net worth as the one number, with a trend; split into contributions vs market movement | Overview hero; `networth_daily` with cumulative contributions; `/api/investments/contributions` |
| Savings rate as the leading indicator; investable surplus | `savings_rate_month`, `savings_rate_12m`, `investable_surplus`, `invested_share_12m` |
| Emergency fund in months of essential expenses (3-6 typical), runway in months of total burn | `emergency_cover` (vs configured target, with status), `runway_months` |
| Spending by category hierarchy, merchant, payment method; trends over single months | spend tree group → category → merchant, any level order, `rail` split, MoM / YoY / vs-average |
| Recurring and subscription detection by payee + amount band + cadence, excluding habitual spend; "price went up" alerts | `recurring.py` (merchant + account + cadence key, amount clustering merged over time, status, price changes, forecast) |
| XIRR from actual dated flows (not average cost), reliable only over longer histories | uniform node XIRR with `xirr_reliable` (≥ 1 year of flows) |
| Asset allocation vs target with a rebalance band (±5 points typical) | `/api/investments/allocation` with drift and the trade that restores each target |
| SIP tracking: consistency, missed months, step-up | `/api/investments/sips` |
| India tax: FIFO lots, LT/ST by holding period, ₹1.25 L equity LTCG exemption, harvesting | lots with `days_to_long_term`, `/api/investments/tax` (harvestable LTCG, loss candidates, turning long-term) |
| Card health: billed vs unbilled, due dates, utilisation | `/api/liabilities` (due date and limit from statements, utilisation) |
| Cash-flow forecasting | `upcoming` from active recurring streams |
| Fewer metrics up front, detail on demand | Overview shows hero + 6-8 metrics + attention; everything else is a drill-down |

Sources: kubera.com/blog/financial-dashboard, klipfolio.com/blog/personal-finance-kpis,
quicken.com/blog/5-personal-finance-kpis, financialaha.com personal-finance-dashboard guide, freefincal.com
(portfolio dashboards, XIRR, SIP tracking), plaid.com/blog/recurring-transactions,
gigurra.github.io/subscription-detector/algorithm.

## 3. Data audit (one real installation, before v3 migration)

| dimension | coverage | consequence |
|---|---|---|
| Ledger history | about 7 years; 81 months with ≥ 15 rows; one month with **zero** rows; one partial month | month status (C7) must flag both; burn and averages use complete months only |
| Accounts | 3 bank accounts (one carries > 99 % of bank rows), 4 cards | per-account coverage matters: one silent source hides behind the others |
| Spend categorisation | by value, 22.6 % "Other", 39.0 % "Paid to people" (UPI P2P), 6.1 % "Wallets & UPI apps": **about 68 % of spend value has no real merchant category** all-time; over the last 12 months 46 % of spend has a real category | the review queue (`/api/review/uncategorised`) is a must; the top 10 merchants of "Other" carry 49 % of its value, and the top 10 payees carry 69 % of P2P, so ~10 config rules fix over half the unclassified spend |
| Merchant identity | 1 blank merchant; ~2,000 distinct raw merchant strings for spend (no aliasing in v2) | v3 `merchant` + aliases; recurring detection keys on merchant id |
| Payment rail | of bank rows, about 81 % name UPI, 9 % NACH, 5 % NEFT, 1 % IMPS, < 1 % ATM (text match) | rail is a reliable slice; v3 stores it as a column |
| Network reference | 51 % of rows carry a UPI/IMPS/NEFT reference | strong-key dedupe works for half the rows |
| Income | salary is 70 % of income value, money received from people 28 % | income tree separates `Earned` from `From people` |
| Card statements | 176 statement summaries with total due only (v2 had no due date, minimum due or limit) | v3 `card_cycle` carries them; until parsers fill them, due dates are estimated and labelled |
| Bank balances | anchors exist for 1 of 3 bank accounts | cash for the other accounts is unknown, not zero; reported as such |
| Investments | 772 trades since 2020 across 9 asset classes; 262 SIP instalments across 12 funds | SIP discipline and XIRR are well supported |
| Trade platform | 69 % of v2 trade rows had no platform | v3 platform accounts + depository attribution; the rest stays unknown until a document names it |
| Trade provenance | v2 `source` strings grew on every resolve (a concatenation bug) | v3 provenance rows (`trade_source`) |
| Prices | 74 instruments, daily | history valuation is exact on dates with prices |
| Snapshots | only days since snapshots began | cash history before that is unknown; `networth_daily.cash_p` is NULL there |
| Currency | one foreign-currency row | `amount_orig` kept; totals in INR |

## 4. Metric definitions

All ledger sums are integer paise (C10); rupees only at the API boundary. "Complete months" = month status
`complete` (section 5.6).

| metric | formula |
|---|---|
| income (month) | Σ credits with kind `income` (internal movements excluded) |
| gross spend | Σ debits with kind `spend` |
| refunds | Σ credits with kind `refund` |
| **spend (net)** | gross spend − refunds |
| essential spend | gross spend in the essential groups (`analytics.essential_groups`, default Essentials) |
| **savings** | income − spend |
| **savings rate** | savings / income (null when income ≤ 0); 12-month figure = Σ savings / Σ income over the last 12 complete months |
| invested (from cash) | Σ Buy + SIP amounts in the trade ledger, excluding payroll classes (default EPF) |
| redeemed | Σ Sell amounts, excluding payroll classes |
| net invested | invested − redeemed |
| payroll invested | Σ Buy amounts in payroll classes (deducted from salary; never seen as bank income) |
| unallocated | savings − net invested (cash that stayed, or came out of savings if negative) |
| **investable surplus** | mean savings over the last `burn_months` complete months |
| share of savings invested | Σ net invested / Σ savings over 12 complete months |
| **burn** | mean net spend over the last `burn_months` (6) complete months |
| essential burn | mean essential spend over the same months |
| liquid money | bank balances (stale ones included and flagged) + liquid/overnight/money-market fund holdings + configured liquid classes − card outstanding |
| **runway** | liquid money / burn (months) |
| **emergency cover** | liquid money / essential burn (months); status good ≥ target, warning ≥ target/2, else critical |
| committed monthly outflow | Σ monthly equivalents of active/late recurring debits |
| net worth | investments + bank cash − card outstanding (all open accounts, stale included; closed excluded; family excluded unless household) |
| investments value | Σ units × latest price; EPF/NPS/PPF = latest valuation + contributions since (at cost) + accrual at `epf_rate`/`ppf_rate` (EPF accrues this FY's interest from 1 April on the opening balance, because it is credited yearly) |
| invested (cost) | FIFO cost of open lots (bonus lots at nil cost; splits scale units) |
| **XIRR (any node)** | money-weighted annual return of all dated flows of every instrument ever held under the node (buys −, sells +) plus current value today; `xirr_reliable` false when the first flow is < 1 year old (C8) |
| contribution vs market gain (month) | net contribution = Buy+SIP − Sell; market gain = value(month end) − value(previous month end) − net contribution |
| allocation drift | class share − target; rebalance amount = target × total − value; off target when abs(drift) > band |
| SIP consistency | months with ≥ 1 SIP / months expected (12 complete months, from the first SIP; to the last for stopped SIPs); step-up = median of the last 3 months / median 12 months earlier − 1 |
| card billed / unbilled | billed = statement total due − card-side payments since it; unbilled = card spend since − refunds since − payments beyond the bill (C15) |
| bank balance | latest anchor + Σ signed ledger rows since; `anchor.error` = how far roll-forward missed the next anchor |
| categorised share | 1 − spend in {Other, Uncategorised, Wallets & UPI apps, Paid to people} / all spend |
| comparisons | `prev`: window shifted back by its own months (like for like when partial); `yoy`: shifted 12 months; `avg`: mean of the complete months among the 6 before the window × month-equivalents of the window |

## 5. Dimensions and hierarchies

Every dimension value is `{key, label}` with a stable key (C27; table in API.md section 1). One generic tree node
shape serves every hierarchy (API.md `TreeNode` / `NetworthNode`); the UI renders all of them with one expandable
TreeTable (C2).

### 5.1 Net worth
`Net worth → asset class (incl. Cash) → platform → instrument → lots`; `Credit cards (negative) → card`.

| level | metrics | comparisons | drill to |
|---|---|---|---|
| total | value, assets, liabilities, invested, gain, XIRR, day change | 30 days ago, from `networth_daily` | history chart |
| asset class | value, share, target, drift, invested, gain, gain %, XIRR, ST/LT gains | change 30 d / 1 y | platforms |
| platform | value, share of class, invested, gain, XIRR (incl. closed positions) | | instruments + closed positions |
| instrument | units, price (date, stale), value, invested, gain, XIRR | price history | holding drawer: lots (term, days to long-term), realised lots, trades, prices |
| cash account / card | balance with `as_of`, stale badge; card billed/unbilled | | account ledger (`/api/txns?account=`) |

Default summary: the hero number, 30-day change split into contributions vs market, and the allocation bar with
targets.

### 5.2 Spending
`Spending → group → category → merchant → transactions`, with level order configurable (`levels=`), sliced by month,
account, account type and rail.

| level | metrics | comparisons |
|---|---|---|
| total | net spend, count | prev, yoy, 6-month average |
| group | value, share, budget (sum of its categories) | same |
| category | value, share, budget, budget used | same |
| merchant | value, count, share | same (stopped merchants still appear, with value 0) |
| transaction | the ledger row and its sources | |

Cross-filters: any of account, account_type, rail, group, category, merchant, q, min/max; facets ignore their own
filter. Default summary: this month vs pace and average, the top 3 movers, and the share of spend with a real
category, with a link to the review queue.

### 5.3 Income
`Income → group (Earned, Investment income, From people, Other) → category → payer`, same comparisons.

### 5.4 Investments over time
Contributions vs market gain per month; SIP calendar; XIRR at every level on one basis; allocation drift; tax view.

### 5.5 Liabilities
Cards: outstanding (billed, unbilled), statement and due dates (estimated and labelled when missing), minimum due,
utilisation vs limit, paid from which account. Loans: EMI streams from recurring detection (balances need a loan
statement; see the gaps).

### 5.6 Time and completeness
Month status, from per-account coverage (C7): `partial` (current month), `missing` (no account has rows), `gaps`
(an account active around the month has no rows and no statement covering it; `gaps` names it), `complete`. Only
complete months feed averages, burn and `avg` comparisons. The UI hatches partial and gap months (DESIGN.md).

### 5.7 Recurring
Stream key = direction : merchant : account : cadence; it never includes the amount, so a price change keeps the
stream. Types: income, rent, emi, insurance, subscription, bill, people, investment. Statuses: active, late, stopped
(kept 400 days). The next 35 days of expected occurrences form the forecast.

## 6. Gap analysis

What the earlier UI and API showed: net worth, class/holding tables, a flat category list against budgets, the top
merchants, a 12-month series, a heuristic subscription list, card dues and an unusual-spend list. All prioritised gaps
below are now implemented unless marked.

| priority | gap | status |
|---|---|---|
| must | hierarchical spending and income with comparisons and drill to rows | done (`/api/spending`, `/api/income`, node filters) |
| must | categorisation coverage made visible and fixable (≈ 68 % of spend value unclassified) | done (`categorised_share`, `/api/review/uncategorised`); fixing it still needs the user's config rules |
| must | month completeness per account (silent sources) | done (C7) |
| must | metric definitions with formulas returned to the UI | done (`metrics[].formula`, `inputs`) |
| must | savings rate, burn, runway, emergency cover on complete months only | done |
| must | uniform XIRR at every level, contributions vs market gain | done (C8, `networth_daily.contributions_p`) |
| must | stale balances never silently dropped; household rule | done (C9, C18) |
| must | stable keys for every dimension; paise sums | done (C27, C10) |
| must | one typed API contract | done (C23) |
| should | rail slice (UPI / card / NACH / NEFT) | done (`levels=rail`, `split=rail`, filter `rail`) |
| should | allocation drift and rebalance amounts; SIP discipline; tax harvesting view | done |
| should | recurring streams with status, price changes, forecast | done (materialised) |
| should | card due dates, minimum due, limits, utilisation | done in API; **parsers must fill due date / min due / limit** (MAIN, SCHEMA §8) |
| should | acceptance checks vs independent truth | done (`analytics/verify.py`, `python -m finboard verify`) |
| could | loan balances and amortisation | not started: needs loan statements as a document kind |
| could | goals (target amount and date, required monthly saving) | not started: needs a config shape and a UI page |
| could | merchant aliasing UI (merge two merchants) and per-transaction category override | not started: needs a manual-entry kind in SCHEMA |
| could | benchmark comparison (portfolio XIRR vs an index over the same flows) | not started: needs index price history |
| could | budget forecasting by category from recurring + pace | partial (pace for the total only) |

## 7. Mapping to the UI (docs/DESIGN.md information architecture)

| DESIGN.md destination | endpoints | components |
|---|---|---|
| Overview `/` | `/api/overview`, `/api/networth/history?step=week`, `/api/version` | HeroNumber (net worth), AreaStack (history), SegmentBar (allocation vs target), Stat tiles (metrics with formula tooltips), "Needs attention" list (attention links), BarList (movers) |
| Investments `/investments` | `/api/networth` (class → platform → holding TreeTable), `/api/investments?group_by=`, `/api/investments/allocation`, `/api/investments/contributions`, `/api/investments/sips`, `/api/investments/tax` | TreeTable, Treemap, GroupedBars (contributions vs market gain), SIP calendar, Table |
| holding drawer `?instrument=<key>` | `/api/investments/holding` | Drawer: lots table (term, days to long-term), trades, Sparkline |
| Cash flow `/cashflow` | `/api/cashflow` (series, split), `/api/spending`, `/api/income`, `/api/recurring`, `/api/review/uncategorised` | GroupedBars with hatched partial/gap months, TreeTable (group → category → merchant), Chips for compare mode and levels, FilterBar |
| Accounts `/accounts`, `/accounts/:key` | `/api/accounts`, `/api/liabilities`, `/api/txns?account=<key>` | account tiles with "as of" and stale badge, card tiles (billed, unbilled, due, utilisation) |
| Activity `/activity` | `/api/txns` (facets), `/api/txns/<id>` | Table, FilterBar, Drawer with sources ("how was this computed") |
| Data health `/health` | `/api/system`, `/api/version` | month coverage grid per account, verify pass/fail, link coverage, kind violations, unparsed queue |

## 8. API contract

See [API.md](API.md). Responses are defined once in `backend/finboard/api/schemas.py`; `frontend/src/api/types.gen.ts`
is generated from them; `backend/tests/test_api.py` validates every endpoint against them on a synthetic v3 database.

## 9. Validation (provisional: a scratch migration of a real database copy; the official run follows the DB agent's migrate sign-off)

v2 engine (committed code) vs v3 analytics on the migrated copy of the same snapshot:

| figure | difference |
|---|---|
| investments value, cash, every asset class (incl. EPF, NPS, PPF) | 0.000 % |
| net worth | 0.001 % |
| holdings | 35 of 35 identical |
| invested (FIFO cost) | +0.23 %; portfolio XIRR −0.84 points (v3 trade ledger re-resolved by the DB agent) |
| card outstanding | −0.31 % (paid now from card-side credits, C15) |
| monthly income / net spend, 31 months | 19 months identical; 12 differ because v3 re-classifies and re-dedupes the ledger (DB-owned; listed in the DB agent's compare) |
| spend tree root vs monthly series | 0 paise |
| materialised `networth_daily` today vs live engine | ₹0.00 |
| every endpoint (19 checked) | validates against its schema; slowest 0.25 s; `materialize.run` 1.5 s per resolve |

`finboard verify` on the migrated copy: MF units vs registrar CAS 13/13 pass, demat vs depository 30/30, bank
roll-forward vs statements 295/295, materialised vs live 1/1. **Card cycle identity: 12 pass, 47 fail, 120 skipped.**
61 % of consecutive `card_cycle` rows are under 25 days apart, which suggests due-date reminders stored as
statements (pseudo-cycles; this also shortens the `paid` window in `v_card_cycles`). Among genuine monthly pairs,
the ledger misses card rows or interest/fees that the statements contain. Both are for the DB agent and parsers;
verify reports the details.

Month completeness on the same copy (31 months): 25 complete, 1 partial, 4 with gaps (1-2 silent regular sources
each), 1 missing.

Expected differences by design (to be stated in every v2-vs-v3 compare/verify report):
- **C9:** v2 left cards with no activity for 60 days out of net worth. v3 keeps every open account, flagged stale.
  Net worth differs by exactly the outstanding on those cards (zero on this snapshot).
- **C18:** family accounts are excluded from net worth and cash flow by default.
- **C15:** card `paid` comes from card-side credits, so cycles that v2 linked from the bank side may change status.

Acceptance at cut-over: `python -m finboard verify` on the migrated database, with every failure explained.

### 9.1 Round 2 (N2, N3): independent verify on a fresh scratch migration (provisional)

| check (kind) | result | threshold (runbook) |
|---|---|---|
| alert_rollforward (independent) | **pass**: 1 bank account with alert balances; 91.2 % of 1,242 checkable pairs within ₹1 (median ₹0); 227 pairs listed as ordering artefacts (the miss equals one same-day row on the other side of the anchor: bank event order ≠ alert arrival order); 109 real misses | ≥ 80 % of checkable pairs within ₹1, per account with ≥ 10 pairs |
| cas_pre_correction (independent) | **fail**: 32 of 43 CAS instruments agree before correction (74 %); the 11 are listed with reasons: 5 provisional ledger short, 5 long, 1 known only from documents; 2 `cas_adjust` trades worth 0.1 % of investments | ≥ 90 % agree and cas_adjust value ≤ 2 % of investments |
| networth_jumps (independent) | **fail**: 12 days, every one a trade day in the moving class (fill price far from the price feed: units × (feed − fill), i.e. a price-mapping problem for that instrument); 2 EPF revaluations listed (passbook dates), not failures | 0 unexplained days above 5 % of investments; a priced class moving ≤ 35 % of itself in a day counts as a market move |
| card_cycle_identity (independent) | **fail**: 18 of 81 checkable statement pairs agree (22 %); 14 skipped (no printed statement date) | ≥ 80 % |
| mf_units_vs_cas, demat_vs_depository, bank_statement_rollforward, networth_today (consistency) | pass (by construction) | not gating |

`cutover_ready` is **false** on this copy. Remaining work by owner: CAS disagreements (alert/evidence parsing, DB +
MAIN), price mapping for the 12 trade days (prices), card ledgers vs statements (card statement lines as authority,
DB). The judge decides whether thresholds change.

**N2 fixed:** EPF is the sum over members of each member's latest valuation. Over the last 120 days of the
materialised series, EPF's share of investments stays between 11.1 % and 14.7 % (before: a fall to 0.9 % and a 12 %
one-day jump).

## 10. Open questions for the user
1. Should money received from people (often splitting shared bills) count as income (today's behaviour), or net
   against spending in the same category?
2. Which groups are "essential" for the emergency-fund metric (default: Essentials), and how many months is the
   target (default 6)?
3. Should EPF and other payroll deductions count in the savings rate (today they are tracked separately as
   `payroll_invested`)?
4. Card credit limits: can statements be relied on, or should `analytics.card_limits` be set?
5. Goals (house, education, retirement): worth a configuration section and a page?

## 11. Pending data gaps (after the seed sheet was removed, 2026-12-09)
1. ~~AMZN 2.53 shares (INDmoney): no statement yet.~~ Resolved 2026-12-10: held on Vested, not INDmoney. Vested's mailed
   DriveWealth trade confirmation gives 2.527535 units; its cash ledger (account statement) is read and checks the buy.
2. QCOM: save the E*TRADE 2025 orders page. Dividends are untracked; they may sit in a separate brokerage
   account, whose statement would need its own parser.
3. ~~GROWW and OYO (bought unlisted): origin and cost are unknown.~~ Resolved: the deal statements are read, with
   their real purchase dates and costs.
4. ~~Mother's Kotak Gold Silver FoF: one SIP instalment has no mail.~~ Resolved 2026-12-09: her Groww order
   history (mailed as XLSX) has every instalment; there was no November one. The CAS check passes.
5. ~~Nippon Small Cap: demat 859.6 vs trades 1078.7.~~ Resolved 2026-12-09: no missing trade. The 2026-02-27 SIP
   (219.101 units) reached demat after the 2026-02-28 statement; the CAS check now allows the 3-day settlement lag.
6. Demerger cost split: the parent keeps its full cost and TMCV is held at nil cost until the cost-of-acquisition
   split is known.
7. The UI console check couldn't run: Homebrew node is missing libsimdjson.
8. data/seed/NET_WORTH.xlsx is still on disk, unused. Archive or delete it once the user decides.
