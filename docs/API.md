# finboard API

The single contract between the backend and the UI. Responses are defined once, as pydantic models in
`backend/finboard/api/schemas.py`. The TypeScript types the UI imports are generated from them:

```sh
.venv/bin/python -m finboard.api.schemas > frontend/src/api/types.gen.ts
```

Contract tests (`backend/tests/test_api.py`) validate every endpoint's response against its model on a synthetic
schema-v3 database. Unknown fields are rejected, so any drift fails the suite. The model name for each endpoint is
given below (`→ Model`). All examples use synthetic values.

## 1. Basics

| | |
|---|---|
| Base | `http://127.0.0.1:8765` (`FIN_PORT` overrides the port). Same origin as the UI; the Vite dev server proxies `/api` |
| Security | Requests whose `Host` header is not exactly `127.0.0.1:<port>` or `localhost:<port>` get **400** `{"error":"forbidden host"}`. No CORS headers are ever sent |
| Method | `GET`, plus one write: `POST /api/rules/category`. Every non-GET request must send `Content-Type: application/json` (else **415**) and `Origin: http://127.0.0.1:<port>` or `http://localhost:<port>` (else **403**, including a missing Origin), so a cross-site form or `text/plain` POST can't reach it |
| Errors | `{"error": "..."}` with **400** (bad parameter), **404** (unknown id/route), **503** (schema incomplete: `{"error":"schema unavailable","missing":["v_ledger.amount_p", ...],"hint":"..."}`). In the 503 case the UI shows an explicit "unavailable" state, never zeros |
| Database | Every endpoint except `/api/health` and the setup endpoints needs the schema-v3 views (docs/SCHEMA.md). Their columns are checked on every request against `analytics/store.py` `REQUIRED` |
| Freshness | Poll `/api/version` every 5-10 s and refetch views only when `ledger_version` changes (RULINGS C4) |
| Closed items | `/api/networth`, `/api/investments`, `/api/accounts` and `/api/liabilities` leave out accounts, cards, platforms, classes and closed positions whose value is within ₹1 of zero with nothing open, and return `hidden_closed: N`; `include_closed=1` shows them. History, activity, realised gains and every XIRR keep their flows |
| Unknown platform | a holding with no evidence of where it is held has platform `{key: "unknown", label: "Unknown"}` (never a guessed broker) |
| Targets and budgets | appear only when configured: `Allocation.has_targets` false means show the actual mix only (no ticks, drift, rebalancing or attention); `TreeNode.budget` is null without `monthly_budget`; `this_month.avg_spend` is "your usual" (mean of the last 3 complete months, `avg_basis`) |
| Household | Every endpoint accepts `include_family=1`. By default, accounts not included in my finances (owner `family` while config `household` is false) are left out of net worth, cash flow and lists |

### Conventions
- **Money** is INR rupees as a JSON number. Fields ending in `_p` are integer paise, which makes them exact: tree
  nodes carry `value_p`, and a parent's `value_p` equals the sum of its children's.
- **Ratios** are fractions (`0.25` = 25 %). `xirr` is an annualised fraction.
- **Dates** are `YYYY-MM-DD`; **timestamps** are `YYYY-MM-DDTHH:MM:SS` (local institution time).
- **Dimension values** are a `Ref` `{ "key": "...", "label": "..." }`. `key` is stable and is what filters, URLs and
  config carry. `label` is for display only (RULINGS C27).

| dimension | key | example key | example label |
|---|---|---|---|
| account | account key | `card:example:1234` | `Example CC xx1234` |
| group (category group) | `g<category id>`, or `g:<name>` for a config-only group | `g1` | `Essentials` |
| category | category id, or `none` | `12` | `Groceries` |
| merchant | merchant id, or `none` | `57` | `SHOP NAME` |
| rail | rail code | `upi` | `UPI` |
| instrument | instrument key (ISIN when known) | `INF000000001` | `Example Index Fund` |
| platform | platform account key | `platform:example app` | `Example App` |
| month | `YYYY-MM` | `2026-10` | `2026-10` |

- **Ledger ids**: `txn.id` and `trade.id` are deterministic 52-bit integers derived from the row's `uid`, so they
  survive rebuilds. `uid` is the canonical string identity.

## 2. Query grammar

### `period` (default `12m`)
| value | window |
|---|---|
| `this_month`, `last_month` | one calendar month |
| `3m`, `6m`, `12m`, `24m` (any `Nm`, 1-240) | N calendar months ending with the current month |
| `ytd` | 1 Jan to today |
| `fy`, `last_fy` | Indian financial year, 1 Apr to 31 Mar |
| `all` | from the first ledger row |
| `YYYY-MM`, `YYYY`, `FYyy-yy` | that month, calendar year, or financial year |
| `from=YYYY-MM-DD&to=YYYY-MM-DD` | explicit, inclusive; overrides `period` |

Every response that takes a period echoes it as `Period`:
`{ "from": "2025-12-01", "to": "2026-11-30", "label": "last 12 months", "months": 12, "partial": false }`.
`partial` is true when the window contains today.

### `compare` (trees: comma list, default `prev`; cash flow: one value)
| mode | meaning |
|---|---|
| `prev` | the same window shifted back by its own length in months. A partial window compares like for like (1-15 Nov vs 1-15 Oct) |
| `yoy` | the same window one year earlier |
| `avg` | the mean per month of the **complete** months among the 6 before the window, scaled to the window's month-equivalents (a partial month counts as days covered / days in month) |
| `none` | no comparison |

Each node then carries `compare: { prev: { value, delta, delta_pct }, ... }` (a mode is `null` when there's no data).

### Filters (ledger, trees, cash flow)
`account`, `account_type` (`bank`/`card`), `kind`, `direction` (`debit`/`credit`), `group`, `category`, `merchant`,
`rail`, `month` (`YYYY-MM`), `from`, `to` (inclusive dates), `q` (substring of the merchant, category or account
label), `min`, `max` (rupees). Keys are exact. Every tree node returns the `filters` that list exactly its rows
through `/api/txns` (plus `kind=spend` or `kind=income` for the spend and income trees).

### `levels` (trees)
A comma list of distinct dimensions from `group, category, merchant, account, account_type, rail, month`.
Defaults: spending and income use `group,category,merchant`. Example: `levels=rail,merchant` gives "how did I pay,
then who".

### `top` (trees, splits)
The maximum number of children per node (default 8; 1-100). Keys after the top N fold into one node with
`others: true`, `key: "others"`, `label: "N others"` and `excluded_keys` (the kept keys). Month levels never fold.

## 3. Endpoints

### Meta and freshness
| endpoint | params | → model | purpose |
|---|---|---|---|
| `/api/health` | | `{ok: true}` | liveness |
| `/api/version` | | `Version` | `ledger_version` (bumped by every resolve); `feeds.{mail,sms,prices}` = `Feed {at, age_seconds, expected_seconds, lag, late}` judged against each feed's own cadence (mail 1 h, SMS 15 min, prices one trading day; prices timed by the price job's finish); `oldest_feed` = the worst `lag`, and a feed that never reported is the oldest |
| `/api/meta` | | `Meta` | taxonomy (groups → categories, essential flags), rails, kinds, accounts (key, label, type, first/last row), months with status and gaps, asset classes, platforms, period keywords, settings (targets, budgets, thresholds) |
| `/api/system` | | `System` | data health: jobs, unparsed queue (`unparsed` latest 200 messages and `unparsed_formats` grouped by wording, both masked by `core/redact.py`; `unparsed_recent` counts the last 90 days, which is what the Overview flags), sender coverage, documents, link coverage, kind violations, reconciliation, `verify` results (checks labelled `independent` or `consistency`, `cutover_ready`, thresholds, statement coverage), month coverage (24 months), feeds, `latest_price_date`, `sms_cursor_reset` (text when the SMS cursor was reset, else null), ledger span and version |

### Overview (default landing)
`/api/overview?period=` → `Overview`. The period applies to `categorised_share` only; the other metrics use fixed windows (below).
```json
{ "net_worth": { "value": 5200000, "investments": 4100000, "cash": 1150000, "card_outstanding": 50000,
                 "invested": 3300000, "gain": 800000, "xirr": 0.124, "day_change": 6200,
                 "investments_30d_ago": 4020000, "investments_change_30d": 80000, "contributions_30d": 30000 },
  "metrics": [ { "id": "savings_rate_12m", "label": "Savings rate (12 complete months)", "value": 0.41, "unit": "ratio",
                 "formula": "sum(income - net spend) / sum(income)", "inputs": {"income": 2400000, "spend": 1416000},
                 "window": "2025-11 to 2026-10", "status": null } ],
  "this_month": { "month": "2026-11", "spend": 41000, "income": 200000, "invested": 30000, "projected_spend": 82000,
                  "avg_spend": 79000, "days_elapsed": 15, "days_in_month": 30 },
  "series": [ "13 x MonthRow" ], "allocation": [ { "class": "Mutual Funds", "value": 2100000, "pct": 0.4, "target": 0.5, "drift": -0.1 } ],
  "movers": [ { "category": {"key": "12", "label": "Groceries"}, "this_month": 9000, "avg_to_date": 6000, "delta": 3000,
                "filters": {"category": "12", "month": "2026-11"} } ],
  "upcoming": [ { "date": "2026-11-20", "merchant": "EXAMPLE STREAM", "amount": 499, "direction": "debit", "type": "subscription", "stream": "debit:m57:card:example:1234:monthly" } ],
  "attention": [ { "level": "warning", "kind": "card_due", "text": "Example CC xx1234: bill due 2026-11-18", "amount": 12000,
                   "link": { "page": "accounts", "account": "card:example:1234" } } ],
  "insights": [ { "level": "info", "text": "Top 5 holdings are 48% of the portfolio." } ] }
```
Metric ids: `net_worth`, `savings_rate_month`, `savings_rate_12m`, `burn`, `essential_burn`, `liquid_assets`,
`runway_months`, `emergency_cover` (has `status`: good, warning or critical against the configured target months),
`investable_surplus`, `invested_share_12m`, `committed_monthly`, `card_outstanding`, `categorised_share`, `xirr`.
Each metric carries its `formula` and `inputs`, so the UI can explain any number. On a first run (no ledger rows and no trades) attention holds only setup steps instead: `setup_mail`, `setup_sms`,
`setup_cas`, `setup_bank_statement`, each explaining itself and linking to `/health`. Otherwise attention kinds: `card_due`,
`stale_balance`, `allocation`, `sip`, `income_late`, `price_change`, `unusual`, `emergency_fund`, `categorise`,
`data_gap`, `stale_price`. Each has a `link` the UI can route to.

### Net worth
| endpoint | params | → model |
|---|---|---|
| `/api/networth` | | `NetworthTree` |
| `/api/networth/history` | `step=day\|week\|month` (default week), `from=YYYY-MM-DD` | `NetworthHistory` |
| `/api/networth/moves` | | `Moves` |
| `/api/networth/yearly` | `basis=calendar\|fy` (default calendar) | `Yearly` |


`Moves` compares today's valuation with the latest earlier daily snapshot (the valuation as seen that day) and splits the
change into `buckets` that add up to it: `market` (units held at the baseline × price change), `interest` (EPF/NPS/PPF
accrual or a new statement value, net of money put in), `spending_income` (bank balances less card dues, net of money
moved into or out of investments), `back_dated` (data changes: units that changed with no trade dated after the
baseline behind them, as when a statement adds, corrects or removes an older trade) and `unexplained` (the rest).
Money moved between one's own accounts is no gain: `transfer` reports it (`amount` into investments, the purchases in
`rows`, `at_cost` the part still held at cost such as a fund purchase awaiting units) and the buckets net it out. The
snapshot stores each holding's units and price, so the baseline is exact; against an older snapshot without them, data
changes land in `unexplained` and `note` says so. `classes` gives the split per asset class, `rows` per holding,
`gainers` and `losers` the top five by market move. Before a first earlier snapshot exists, `available` is false and
`note` says why.

`Yearly` (`/api/networth/yearly?basis=calendar|fy`, default calendar) gives investments per calendar or financial year
from `networth_daily`: `start_value` (the day before the period; 0 before the first trade), `money_added` (purchases
less sales), `growth` (end − start − money added), `growth_pct` (growth ÷ (start + money added / 2)), `end_value`,
`classes` at the end, and `partial: true` for the period still running. Cash is not included (no history).
The tree runs Net worth → asset class (incl. `Cash`) → platform → instrument, plus a negative `Credit cards` node
(`liability: true`) → card. Each investment node has `value, invested, gain, gain_pct, xirr, xirr_basis,
annualised, xirr_reliable, day_change, st_gain, lt_gain, count, first_flow, share_total`. Class nodes add
`allocation_pct, target, drift, change_30d, change_1y`; instrument leaves add `units, price, price_date, stale`.
Under each platform, a `Closed positions` child (`key: "closed"`) carries the flows of instruments since sold, so a
parent's XIRR is the XIRR of the union of its children's flows. Cash and card leaves carry `as_of` and `stale`. Every
node has `drill` (the params for the next view, e.g. `{"instrument": "INF000000001"}`).
History points: `{ date, value, invested, gain, classes: {class: value}, cash, card_outstanding, net_worth }`.
`cash`, `card_outstanding` and `net_worth` are `null` before the first daily snapshot. History is read from the
materialised `networth_daily` table; `materialized: false` means resolve hasn't run yet.

### Cash flow
`/api/cashflow?period=&compare=prev|yoy&split=group|category|rail|account|merchant&top=&<filters>` → `Cashflow`

`series` is one `MonthRow` per month: `income, gross_spend, refunds, received_back, family_in, spend (net), essential_spend, savings,
savings_rate, invested, redeemed, net_invested, payroll_invested, unallocated, txn_count, status, gaps`. `status` is
`complete | partial | gaps | missing | before_data`; `gaps` lists the accounts (`Ref`) with no rows that month;
`before_data` marks months before the ledger's first row (a new install), which have nothing missing. Draw partial and
gap months hatched (DESIGN.md). `totals` sums the window; `compare.totals` covers the comparison window; `split` is a
month × key matrix of gross spend: `{ by, keys: [Ref], rows: [{ month, values: {key: rupees} }] }`. With
transaction filters, `invested`/`redeemed` still come from the trade ledger (`note` says so).

### Spending and income trees
`/api/spending?period=&compare=&levels=&top=&<filters>` and `/api/income?...` → `Tree`
```json
{ "period": {"from": "2026-10-01", "to": "2026-10-31", "label": "Oct 2026", "months": 1, "partial": false},
  "levels": ["group", "category", "merchant"], "filters": {}, "compare": {"prev": {"from": "2026-09-01", "...": "..."}},
  "tree": { "id": "total", "level": "total", "key": "total", "label": "Total", "value_p": 3134900, "value": 31349, "count": 61,
            "share": null, "share_total": 1.0, "filters": {"from": "2026-10-01", "to": "2026-10-31"},
            "compare": {"prev": {"value": 31849, "delta": -500, "delta_pct": -0.0157}},
            "children": [ { "id": "g1", "level": "group", "key": "g1", "label": "Essentials", "value": 28000, "share": 0.893,
                            "budget": 2500, "filters": {"from": "...", "to": "...", "group": "g1"},
                            "children": [ { "id": "g1/12", "level": "category", "key": "12", "label": "Groceries",
                                            "budget": 2500, "budget_used": 1.2, "children": [ "merchant nodes" ] } ] } ] } }
```
`received_back` (money from people, when config `analytics.people_credits = "net_against_spend"`) is netted in
spend; with the default `"income"` it stays income. `family_in` (money from family accounts) is reported but is
neither income nor netted. Net spend = gross_spend − refunds − received_back.

The spend tree's value is net spend: refunds form a negative `Refunds` group, and money received back from people a
negative `Received back` group. `budget` is the configured monthly
budget × month-equivalents (category level, summed into groups).

### Ledger
| endpoint | params | → model |
|---|---|---|
| `/api/txns` | filters, `limit` (1-1000, default 100), `offset`, `sort=ts\|amount\|merchant\|category\|account`, `dir=desc\|asc`, `facets=0\|1` | `TxnList` |
| `/api/txns/<id>` | | `TxnDetail` (the row and its `sources`: role, channel, received, sender, subject, file name) |

Rows (`Txn`): `id, uid, ts, amount, amount_p, direction, kind, currency, amount_orig, account (Ref), account_type,
group, category, merchant, rail (Refs), origin, internal, link_kind, linked_txn_id, linked_trade_id, refunded`.
`facets` has one list per dimension (`month, group, category, merchant, account, rail, kind, account_type`) of
`{ key, label, n, debit, credit }`. Each facet ignores its own filter, so a cross-filter UI can still show the
alternatives.

### Investments
| endpoint | params | → model |
|---|---|---|
| `/api/investments` | `group_by=class\|platform\|instrument` | `Returns` (rows with `key, label, invested, value, gain, gain_pct, xirr, xirr_basis, xirr_reliable, share, ...`; instrument rows add `class, platform, units, price, avg_cost, held_days, stale`) |
| `/api/investments/holding` | `instrument=<key>` (required) | `Holding`: `holding` row, open FIFO `lots` (date, units, cost, value, gain, held_days, `term` long/short, `days_to_long_term`), `realized` lots, `trades`, `prices` (3 years) |
| `/api/investments/contributions` | `period` | `Contributions`: per month `contributed, withdrawn, net_contribution, cumulative_contribution, value, cost_basis, market_gain, unrealised_gain` |
| `/api/investments/sips` | | `Sips` (payroll deductions such as EPF are not SIPs): per SIP instrument `status` (active/paused/stopped), `monthly_amount`, `consistency_12m`, `missed_months_12m`, `step_up`, `calendar_12m` |
| `/api/investments/allocation` | | `Allocation`: rows `class, value, pct, target, drift, off_target, rebalance_amount`, `band`, `untargeted` |
| `/api/investments/tax` | | `Tax`: realised by FY, unrealised st/lt, LTCG exemption left, `harvestable_ltcg`, harvest and loss candidates, `turning_long_term`; `by_investor`: the same per person, because the exemption and loss set-off belong to one PAN (crypto losses offset nothing; 4% cess included) |
| `/api/investments/benchmark` | | `Benchmark`: per market-priced class and in total, `value`/`xirr` beside `benchmark_value`/`benchmark_xirr`, the same flows on the same dates in one index fund (config `benchmark`); `available: false` until the price job has fetched its NAVs |

### Recurring, accounts, liabilities, review
| endpoint | params | → model |
|---|---|---|
| `/api/recurring` | `status=active\|late\|stopped`, `days` (forecast horizon, default 35) | `Recurring`: `streams` (stable `key`, `type` income/rent/emi/insurance/subscription/bill/people/investment, `period`, `amount`, `amount_change`, `status`, `next`, `monthly_equiv`, `annual`, `txn_uids`, `filters`), `summary` (committed monthly out, recurring monthly in, by type, price changes), `upcoming` |
| `/api/accounts` | | `Accounts`: banks (balance rolled forward from the latest anchor, `as_of`, `stale`, `anchor.error`) and cards (`billed`, `unbilled`, `statement_due`, `due_date`, `min_due`, `credit_limit`, `paid`, `paid_from`, `cycle_status`). Stale accounts stay in totals |
| `/api/liabilities` | | `Liabilities`: cards (+ `outstanding`, `due_date_estimated`, `days_to_due`, `overdue_risk`, `limit`, `utilisation`), `loans` (EMI streams), `totals` |
| `/api/review/uncategorised` | `period`, `top` | `Review`: merchants behind spend with no real category, biggest first, with `share_of_spend`, `cumulative_share_of_unclassified` and a `suggested_rule` for config.json `category_rules` |

### Goals
`/api/goals/fire` → `FireGoal` (`configured: true`), or, when config `analytics.goals.fire.monthly_passive_income` is not
set, `FireGoalSetup` `{configured: false, setup: {config_path, snippet, explanation}}` (200, so an unconfigured goal is
not an error).
Fields: `monthly_passive_income` (today's ₹), `swr`, `inflation`, `real_return`, `target_corpus_today` (12 × monthly
÷ SWR; ₹5 L/month at 3.5 % = ₹17.14 Cr), `target_corpus_future` (at the FI date), `investable_now` with
`breakdown.included[] {key, label, value, locked}` (EPF/PPF/NPS flagged locked; included unless `include_locked` is
false) and `breakdown.excluded[] {key, label, value, reason}` (default: real estate / primary residence / unlisted),
`progress`, `trailing_12m_net_investing` (monthly mean over the last 12 complete months) and its `window
{from, to, months}`, `years_to_fi`, `fi_date` (null when unreachable), `target_year`, `target_age`,
`required_monthly_investment` (when a target is set), `projection[] {year, corpus_today, corpus_nominal,
target_today, target_nominal}` to FI + 5 years, `assumptions[] {key, label, value, unit, source: config|default,
config_path, explanation}` and `formulas`. Definitions: `backend/finboard/analytics/goals.py`.

### Write: category rule
`POST /api/rules/category` with JSON `{"merchant_id": 57, "category": "Groceries"}` or
`{"pattern": "^SHOP NAME", "category": "Coffee", "group": "Lifestyle"}` → `RuleResult`
`{ok, rule: {kind, category, pattern}, group, new_category, sample_matches, resolved: false, resolve_requested_at,
ledger_version, poll: "/api/version"}`.
- `merchant_id` derives an anchored, escaped pattern from the merchant's name.
- The category must exist; with `group`, a new category is created under that group in config.
- Patterns: at most 120 characters, must compile, no nested quantifiers or backreferences, and must run over up to
  2,000 real merchant strings within 50 ms. Anything else is **400**.
- config.json is written atomically, after a timestamped backup in `data/backups/`.
- The resolve that re-applies categories runs asynchronously (state `resolve_requested`, picked up by the watcher
  under the pipeline lock). Poll `/api/version` until `ledger_version` changes.

### First-run setup (no CLI)
Works before any job has created the database. Writes use the same guard as every POST (JSON, same Origin).
| endpoint | body | → model |
|---|---|---|
| `GET /api/setup` | | `SetupState {first_run, demo (a `python -m finboard demo` database), steps[{key: welcome\|gmail\|identity\|sms\|profile\|statements\|sync, done, optional}], gmail{connected, addresses, last_error}, identity{pan, name, dob, pran: presence booleans}, sms{forwarding_seen, full_disk_access, python_path, last_checked}, profile{self_names, employer, family_accounts, fire_monthly_income}, statements[{key, label, why, link, fields[{label, value}], requested, received}], sync{state: idle\|running\|done\|error, phase, progress 0..1, messages, transactions, started_at, error}}` |
| `POST /api/setup/gmail` | `{address, app_password}` | `SetupGmailResult {ok, address, error}`: tests the IMAP login first (at most 5 tests per 10 min, else 429), then stores the app password in the Keychain and sets `gmail.user` |
| `POST /api/setup/identity` | `{pan?, name?, dob?, pran?}` | `SetupIdentityResult {ok, stored[], error}`: validated (PAN format, DOB as DD-MM-YYYY, 12-digit PRAN), stored in the Keychain |
| `POST /api/setup/sms/check` | `{}` | `SmsState`: live re-check of the server process's access to the Messages database |
| `POST /api/setup/profile` | `{self_names?, employer?, family_accounts?, fire_monthly_income?}` | `SetupOk`: writes `self_patterns`, a Salary rule, `accounts.owners`, the FIRE goal |
| `POST /api/setup/statements` | `{key, requested}` | `SetupOk`: remembers that a statement was requested |
| `POST /api/setup/sync` | `{}` | `SetupOk`: starts the first sync in the background (one at a time); progress in `GET /api/setup` |

Secrets go through `core/secrets.py`: on macOS to the Keychain through `security -i` with the command on stdin
(elsewhere to a 0600 `.env` file): never in process arguments, logs or
responses. Presence checks never return a secret (the Keychain one never reads it). config.json writes are atomic with a backup. Invalid input is
400, before any network or Keychain call.

## 4. Where the numbers come from
Definitions and formulas: docs/DATA_PLAN.md section 4. Storage: docs/SCHEMA.md. Derived tables written by analytics
during resolve: `networth_daily`, `recurring_stream`, `recurring_member` (RULINGS C24). Acceptance checks:
`python -m finboard verify` (results on `/api/system`).
