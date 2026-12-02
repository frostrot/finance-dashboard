# Design brief: finboard UI

A calm, warm, premium dashboard for one person's money. Summary first, detail on demand, every number one click
away from the rows that produced it.

## Sources and what we took from them (inspiration only)

| Source | Principle we adopt | How it shows up |
|---|---|---|
| Anthropic / Claude design language (public brand-guidelines skill; claude.ai product UI) | Warm neutrals instead of cold greys; a single warm accent used sparingly; a serif for voice, a sans for work; restraint and clarity over decoration | Paper-and-ink palette (`--bg` warm off-white / warm charcoal), one clay accent, Fraunces for headlines and hero numbers, Inter for UI and tables |
| Apple HIG (Motion) and apple.com product pages | Motion only when it explains something; brief and precise feedback; let people cancel motion; make motion optional; springs over fixed curves for gesture-like movement; big confident type, generous whitespace, one idea per section, scroll-revealed storytelling | One huge number per page, sections that fade/rise in once as they scroll into view, spring-based drawers and selection indicators, nothing loops, `prefers-reduced-motion` turns everything into instant or opacity-only changes |
| CRED / NeoPOP | Dark-first premium feel, tactile surfaces with real depth, playful but crisp micro-interactions, bold contrast | Dark theme is designed, not inverted: layered charcoal surfaces with a 1px top highlight and soft long shadow; cards and chips press down (scale 0.98) and lift on hover; accent glow on the focused element |
| Finance-dashboard UX writing (Toptal, UX Studio, fintech design guides) | Progressive disclosure; trends and exceptions before detail; drill-down paths instead of more navigation; hide advanced controls until needed | Overview tells the story in 5 sections; "Needs attention" surfaces exceptions; every chart mark links to a filtered view; extra table columns behind "More columns" |
| Data-viz method (validated palette, one axis, colour follows entity) | Categorical colours in fixed order, validated for colour-vision deficiency in both themes; recessive grid; hover layer on every chart; a table twin for every chart | `--s1..--s8` tokens below; asset class always keeps its colour; crosshair tooltips; "Show as table" on every chart card |

We copy no logos, brand names, proprietary fonts (no SF Pro, Styrene, Tiempos, CRED fonts), images or layouts.
All fonts are OFL and self-hosted from `node_modules` (no runtime network calls).

## Principles
1. **One story per page.** Each destination opens with a single hero number and a sentence of context; the rest is below the fold, in order of importance.
2. **Summary first, detail on demand.** Cards summarise; clicking any bar, band, row or tile drills into a filtered view. Drawers keep context; full pages are for lists.
3. **Every number is traceable.** Each derived figure can be opened to the rows behind it (holding to trades, category to transactions, account to its ledger) and explains how it was computed.
4. **Calm by default.** Warm neutrals, one accent, colour only where it carries meaning (asset identity, gain/loss, status). No gratuitous gradients, no blinking.
5. **Motion explains change.** Things enter once, selection moves with a spring, numbers count up on first load only. Nothing animates on every refresh.
6. **Always know where you are.** Five top-level destinations, a breadcrumb on every drill-down, filters visible as removable chips, URL holds all state (shareable, back button works).
7. **Keyboard and phone are first-class.** All interactions reachable by keyboard with a visible focus ring; bottom tab bar under 760px; tables scroll horizontally inside their card, never the page.

## Palette tokens

Warm paper and ink. Text never wears a series colour.

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#f6f3ec` | `#121110` | page |
| `--surface` | `#fffdf8` | `#1b1a17` | cards |
| `--surface-2` | `#efebe2` | `#23211d` | sunken areas, chips, table head |
| `--raised` | `#ffffff` | `#28251f` | drawers, tooltips, popovers |
| `--ink` | `#1f1d1a` | `#f2eee6` | primary text |
| `--ink-2` | `#5e5a52` | `#b0aa9e` | secondary text |
| `--ink-3` | `#8c877c` | `#7f796e` | tertiary, axis labels |
| `--line` | `#e6e0d4` | `#2e2b26` | hairlines, grid |
| `--line-strong` | `#cfc8b9` | `#3f3b34` | axis baseline, borders on focus |
| `--accent` | `#c4623a` | `#e07a4f` | the one accent: selection, focus, primary actions |
| `--accent-soft` | `#f4e3d8` | `#3a2419` | selected chip background |
| `--up` | `#2e7d4f` | `#5cc28a` | gains, income |
| `--down` | `#b5452f` | `#ee7a66` | losses, overspend |

Status (reserved, always with an icon + label): good `#2e8b57`/`#5cc28a`, warning `#c98a10`/`#e0a83a`,
serious `#d0662e`/`#ec8a55`, critical `#c0392b`/`#f07067`.

Categorical series: **one distinct hue per asset class** (user decision 2026-12-01: no shared colours, no family
shading, no merged bands). Eleven slots in the stacking order, validated with the data-viz validator on the adjacent
pairs: light vs `#fffdf8` passes every check (worst adjacent CVD ΔE 10.4, normal-vision ΔE 19.8; Crypto is below
3:1 contrast, so charts carry direct labels and a table view); dark vs `#1b1a17` passes every check (worst adjacent
CVD ΔE 10.8, normal-vision ΔE 18.5). Eleven hues exceed what colour alone separates for every pair, so stacked bands
are labelled directly and legends follow the stacking order.

| Slot | Light | Dark | Asset class |
|---|---|---|---|
| s1 | `#3d72c4` | `#5b8ee0` | Mutual Funds |
| s2 | `#d06a3c` | `#e07a48` | Stocks |
| s3 | `#1f9a83` | `#2bb096` | US Stocks |
| s4 | `#d9a21b` | `#c08d18` | Crypto |
| s5 | `#c7608f` | `#d86a98` | Gold |
| s6 | `#5f8f2e` | `#7fae45` | PPF |
| s7 | `#7a5bd0` | `#9b85ec` | EPF |
| s8 | `#8f9a14` | `#9aa62a` | NPS |
| s9 | `#a0522d` | `#b8603e` | Unlisted |
| s10 | `#4f5fa8` | `#7484d0` | P2P Lending |
| s11 | `#c94a4a` | `#e46a66` | Cash |

Cash-flow series reuse the same slots: income s3, spending s2, invested s1.

## Type
- **Display:** Fraunces Variable (OFL, optical-size axis), weights 400-560. Hero numbers, page titles, section titles.
- **UI / data:** Inter Variable (OFL), `font-variant-numeric: tabular-nums` for every figure in tables and tooltips.

| Role | Size / line-height | Font |
|---|---|---|
| Hero number | `clamp(48px, 9vw, 104px)` / 1.0, tracking -0.03em | Fraunces 460 |
| Page title | `clamp(30px, 4vw, 44px)` / 1.1 | Fraunces 480 |
| Section title | 22px / 1.25 | Fraunces 520 |
| Card title | 15px / 1.35, weight 600 | Inter |
| Body | 15px / 1.5 | Inter |
| Small / meta | 13px / 1.45 | Inter |
| Eyebrow | 12px, uppercase, tracking 0.08em, weight 600 | Inter |
| Stat value | 26px / 1.1 | Fraunces 500 |

## Spacing, radius, depth
- Spacing scale (4px base): 4, 8, 12, 16, 24, 32, 48, 64, 96. Sections are separated by 64-96px; cards have 24px padding (16px on phones).
- Content width 1240px max; page gutter `clamp(16px, 4vw, 40px)`.
- Radius: 8 (chips, inputs), 16 (cards), 24 (hero, drawers).
- Depth: light theme uses a 1px hairline ring plus a very soft shadow; dark theme uses a 1px top highlight (`inset 0 1px 0 rgba(255,255,255,.04)`) plus a long soft shadow, so cards read as physical objects.

## Motion
| Token | Value | Use |
|---|---|---|
| `--dur-micro` | 120ms | hover, press, colour changes |
| `--dur-std` | 220ms | toggles, chip selection, tooltips |
| `--dur-page` | 360ms | page and section entrance |
| `--ease-out` | `cubic-bezier(0.22, 1, 0.36, 1)` | entrances (fast start, soft landing) |
| `--ease-in-out` | `cubic-bezier(0.65, 0, 0.35, 1)` | state swaps |
| spring `snappy` | stiffness 520, damping 40 | selection pill, tab indicator |
| spring `gentle` | stiffness 260, damping 32 | drawers, expanding rows |

Rules: sections rise 12px and fade in once when scrolled into view; charts draw in over 600ms on first render only;
hero numbers count up over 900ms on first load only; press = scale 0.98; nothing loops; any animation can be
interrupted. With `prefers-reduced-motion: reduce`, transforms are removed and durations drop to 0 (opacity only).

## Information architecture

```
Overview  /                          net worth hero + FI goal card -> trend -> allocation + this month -> needs attention (top 5, dues first,
                                     then money impact; repeated kinds grouped) -> key numbers -> accounts (the last two hidden on phones)
├─ Investments  /investments         value hero, treemap map, net worth tree, class table, holdings, platforms, gains & tax
│    ├─ ?class=Stocks                holdings filtered to one asset class (breadcrumb)
│    ├─ ?platform=plat:<key>         holdings filtered to one platform
│    ├─ ?tree=<class>/<platform>/<instrument>   open branch of the net worth tree (class -> platform -> holding -> lots)
│    └─ ?holding=<instrument key>    holding drawer: trades, price history, LT/ST split
├─ Cash flow  /cashflow              12m tiles, month by month (partial months hatched), where it went: ONE section with a
│    │                               Hierarchy view (spending + income trees) and a Cross-filter view (?view=explore), subscriptions, unusual
│    ├─ ?month=YYYY-MM&category=<category_id>&merchant=<merchant_id>&account=<account key>   explorer state
│    └─ ?path=<group>/<category_id>/<merchant_id>, ?ipath=...   open branch of the spending / income tree
├─ Accounts  /accounts               totals, bank tiles, Cards & loans (card tiles, dues calendar, utilisation, loans/EMIs), all balances
│    └─ /accounts/<account key>      header ("how computed", as of), monthly in/out, categories, the ledger pre-filtered to the account
├─ Activity  /activity               THE ledger: search and filters, all in the URL; every other page embeds the same component
├─ Goal  /goal                       (from the Overview card) financial independence: progress, projection in today's / future ₹, what counts, assumptions
├─ Categorise  /review               (from Cash flow, Data health and the "categorise" attention item) biggest unclassified merchants, one-click rules
└─ Data health  /health              (freshness pill in the header) per-feed freshness, jobs, failures, unparsed queue, coverage, documents, reconciliation
```

Navigation: top bar on desktop (5 destinations + health pill + theme toggle), bottom tab bar on phones.
Shortcuts: `1`-`5` switch destination, `6` data health, `/` search activity, `t` theme, `Esc` closes a drawer or clears the last filter.

### Rules that keep it trustworthy (docs/RULINGS.md)
- **Stable keys in URLs (C27).** URLs and filters carry keys (`account.key` such as `card:example:4321`, instrument key or
  ISIN, `merchant_id`, `category_id`, ledger `uid`), never display names. Every dimension value arrives as `{key, label}`.
- **Hierarchy first, cross-filter second (C2).** Each hierarchy (spending group -> category -> merchant -> transactions;
  income; net worth class -> platform -> holding -> lots) renders in one `TreeTable`. One branch is open at a time and
  its path is URL state, so back closes it. The cross-filter explorer is the power tool behind it.
- **One ledger (C3).** `Ledger` is the Activity page; account pages, the explorer and tree leaves embed it pre-filtered,
  with the same columns, sort, paging and row details, plus "Open in Activity".
- **Freshness (C4).** The UI polls a cheap version stamp every 7 s and refetches only when it changes. The header pill
  shows the oldest critical feed (mail, SMS, prices), with every feed in its tooltip and on Data health. Every account
  shows "as of".
- **Partial / sparse months (C4).** A month that is in progress or missing an account's data is drawn hatched, its
  axis label gets an asterisk, and the tooltip and a badge say why ("month in progress", "no data from Bank X"),
  so a half-captured month never reads as "spent less".
- **Real data only, unless it says otherwise (C1).** Production builds always read the backend. Demo data is only
  available in the dev server or with an explicit `?data=mock`, and then a persistent amber "Demo data, not yours"
  banner and a tinted header are shown. If the backend is unavailable the UI says so; it never falls back to fake numbers.

## Component inventory
- **Shell:** `TopNav` (animated active pill), `BottomNav` (phone), `HealthPill` (oldest critical feed + health dot), `ThemeToggle`, `Breadcrumbs`.
- **Layout:** `Page` (title, lede, breadcrumb), `Section` (scroll-reveal), `Card`, `ChartCard` (title, note, table toggle), `Grid`.
- **Data display:** `HeroNumber` (count-up), `Stat` tile, `Delta` (signed, coloured, with arrow), `Table` (sortable, row click, optional columns), `BarList` (horizontal bars with target ticks and selection), `Pill`, `StatusBadge`, `Empty`.
- **Charts (SVG, d3-scale/shape):** `AreaStack` (stacked areas + invested line, crosshair, keyboard), `GroupedBars` (clickable months), `LineChart`, `SegmentBar` (part-to-whole), `Treemap` (holdings), `Sparkline`.
- **Interaction:** `Chips` / `Segmented` (spring indicator), `FilterBar` (active filters as removable chips), `Drawer` (holding / transaction detail, focus-trapped, Esc to close), `Tooltip`.
- **Hierarchy and ledger:** `TreeTable` (any hierarchy node: label, amount, share bar, comparison delta, count; expand by click or arrow keys; path in the URL; a selected leaf shows its rows), `Ledger` (the one transaction list: page mode with URL filters, or embedded with fixed filters), `TxnTable` (rows with expandable details).
- **Status:** `DemoBanner`, freshness `HealthPill` (oldest critical feed), `MonthStatus` badge (partial / sparse), `DueBadge` (paid / in N days / overdue), utilisation bar.

## Implementation

```
frontend/
  app.html                 app shell (theme applied before first paint); built to dist/index.html.
                           (index.html and src/app.js, styles.css, config.js are the previous UI, which the running server
                           still serves until cut-over; delete them, and frontend/legacy/, at cut-over)
  scripts/check-dist.mjs   build guard: production bundle defaults to the backend data source (C1)
  scripts/validate-mock.mjs  every mock response validated against the backend's pydantic models (shape, C23) and
                           compared with the real analytics on the synthetic DB (metric ids/labels, FIRE assumptions, no
                           null labels: meaning, REVIEW-2 N11)
  scripts/cutover.sh       the UI part of the cut-over runbook (check, verify a scratch build, then remove the old UI)
  vite.config.ts           dev/preview proxy: fixes Host, and rewrites Origin only for requests from the dev page itself
  vite.config.ts           dev server :5173 proxies /api -> :8765; code-split vendor chunks
  src/
    main.tsx, AppShell.tsx shell: top nav / bottom nav, health pill, theme, shortcuts, lazy routes (wouter)
    api/                   the ONLY data door (contract: docs/API.md)
      types.gen.ts         GENERATED from backend/finboard/api/schemas.py (do not edit)
      types.ts             re-exports the generated types + UI helpers (Ref helpers, UiNode adapters fromTree/fromNetworth)
      source.ts            DataSource: one method per endpoint; selection (production: always http; mock only in dev or ?data=mock)
      http.ts              thin fetches; 503 -> Unavailable (UI shows "unavailable", never zeros); include_family for household view
      mock.ts              synthetic investor producing the generated types; fixtures() for scripts/validate-mock.mjs
      client.ts            hooks per resource (useTxns, useTree, useCashflow, useNetworth, useHolding...); refetch on version change
      DataContext.tsx      snapshot (overview, accounts, liabilities, system, meta, version); polls /api/version every 7 s
    lib/                   format (₹, lakh/crore), colors (class -> slot), url (query-string state), motion, health
    styles/                tokens.css (light/dark tokens), app.css (components)
    components/            ui (Page, Section, Card, ChartCard, Stat, Segmented, CountUp...), Table, Drawer,
                           BarList, AccountsTable, TreeTable, Ledger, TxnTable, icons
    charts/                AreaStack, GroupedBars, LineChart, Sparkline, Treemap (SVG + d3-scale/shape/hierarchy)
    views/                 Overview, Investments, Cashflow, Accounts, AccountDetail, Activity, Health
```

## Data each view reads (docs/API.md)

| View | Endpoints | Drill-downs it offers |
|---|---|---|
| Shell | `/api/version` (poll), snapshot: `/api/overview`, `/api/accounts`, `/api/liabilities`, `/api/system`, `/api/meta` | freshness pill -> Data health |
| Overview | overview (net_worth, metrics with formula/inputs, this_month, series, allocation, attention with links, upcoming, insights), `/api/networth/history` | band -> class, allocation -> class, month -> cash flow, attention -> its `link`, account -> account |
| Investments | `/api/investments?group_by=instrument|class|platform`, `/api/networth` (tree), `/api/investments/tax`, `/api/investments/holding?instrument=` | class / platform filters, tree path, holding drawer (lots, realised, trades, prices) |
| Cash flow | `/api/cashflow` (series with status/gaps, totals), `/api/spending`, `/api/income` (trees), `/api/txns` facets (explorer), `/api/recurring` | month, tree path, group / category / merchant / account / rail cross-filter, leaf -> ledger |
| Accounts | accounts, liabilities (cards with due dates and utilisation, loans), `/api/txns` facets | account -> its page |
| Account | accounts, `/api/txns?account=` (facets by month and category) | month, category -> Activity |
| Activity | `/api/txns` (filters, sort, paging, facets), `/api/txns/<id>` (provenance) | row -> merchant / category / account |
| Data health | `/api/system` (feeds, jobs, verify, month coverage, link coverage, kind violations, reconciliation, coverage, documents, unparsed) | stats -> sections |
