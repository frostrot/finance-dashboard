// The UI's only door to data. One method per API endpoint (docs/API.md), returning the generated contract types
// (types.gen.ts). Two implementations: http.ts (the backend) and mock.ts (a synthetic investor that produces the
// same types, checked at compile time and validated against the backend schemas by scripts/validate-mock.mjs).
import type {
  Accounts, Allocation, Benchmark, Sips, Cashflow, Holding, Liabilities, Meta, Moves, NetworthHistory, NetworthTree, Overview, Recurring,
  Returns, Review, System, Tax, Tree, TxnDetail, TxnList, Version, Yearly,
} from "./types.gen";
import type { FireGoal, FireGoalSetup, RuleResult } from "./types.gen";
import type { SetupGmailResult, SetupIdentityResult, SetupOk, SetupState, SmsState } from "./types.gen";
/** POST /api/setup/identity body (api/setup.py): any subset; values go to Keychain and are never echoed back. */
export interface IdentityInput { pan?: string; name?: string; dob?: string; pran?: string }
/** POST /api/setup/profile body (api/setup.py): writes config.json. */
export interface ProfileInput { self_names?: string[]; employer?: string | null; family_accounts?: string[]; fire_monthly_income?: number | null }
/** POST /api/rules/category body (backend/finboard/api/rules.py). */
export interface CategoryRule { pattern?: string; merchant_id?: number; category: string; group?: string }

/** Ledger and tree filters. Every value is a stable key (docs/API.md, RULINGS C27). */
export type Filters = Partial<Record<"account" | "account_type" | "kind" | "direction" | "group" | "category" | "merchant" | "rail" | "month" | "from" | "to" | "q" | "min" | "max", string>>;
export interface TxnOpts { limit?: number; offset?: number; sort?: "ts" | "amount" | "merchant" | "category" | "account"; dir?: "asc" | "desc"; facets?: boolean }
export interface TreeOpts { period?: string; compare?: string; levels?: string; top?: number; filters?: Filters }
export interface CashflowOpts { period?: string; compare?: "prev" | "yoy"; split?: string; top?: number; filters?: Filters }

export interface DataSource {
  kind: "mock" | "http";
  version(signal?: AbortSignal): Promise<Version>;
  meta(signal?: AbortSignal): Promise<Meta>;
  system(signal?: AbortSignal): Promise<System>;
  overview(period?: string, signal?: AbortSignal): Promise<Overview>;
  /** lists hide closed rows (₹0, nothing held) and report `hidden_closed`; includeClosed brings them back */
  networth(signal?: AbortSignal, includeClosed?: boolean): Promise<NetworthTree>;
  history(step?: "day" | "week" | "month", from?: string, signal?: AbortSignal): Promise<NetworthHistory>;
  /** What moved net worth since the last daily snapshot: market, new trades, back-dated imports, cash, other. */
  moves(signal?: AbortSignal): Promise<Moves>;
  /** Investments per calendar or financial year: start, money added, growth, end. */
  yearly(basis: "calendar" | "fy", signal?: AbortSignal): Promise<Yearly>;
  cashflow(o: CashflowOpts, signal?: AbortSignal): Promise<Cashflow>;
  tree(kind: "spending" | "income", o: TreeOpts, signal?: AbortSignal): Promise<Tree>;
  txns(filters: Filters, opts?: TxnOpts, signal?: AbortSignal): Promise<TxnList>;
  txn(id: number, signal?: AbortSignal): Promise<TxnDetail>;
  investments(groupBy: "class" | "platform" | "instrument", signal?: AbortSignal, includeClosed?: boolean): Promise<Returns>;
  holding(instrument: string, signal?: AbortSignal): Promise<Holding>;
  allocation(signal?: AbortSignal): Promise<Allocation>;
  tax(signal?: AbortSignal): Promise<Tax>;
  /** Each market-priced class against the same money on the same dates in one index fund. */
  sips(signal?: AbortSignal): Promise<Sips>;
  benchmark(signal?: AbortSignal): Promise<Benchmark>;
  recurring(o?: { status?: string; days?: number }, signal?: AbortSignal): Promise<Recurring>;
  accounts(signal?: AbortSignal, includeClosed?: boolean): Promise<Accounts>;
  liabilities(signal?: AbortSignal): Promise<Liabilities>;
  /** Merchants behind spend with no real category, biggest first, each with a suggested config rule (REVIEW-2 N6). */
  review(period?: string, top?: number, signal?: AbortSignal): Promise<Review>;
  /** The FIRE goal: progress, projection and every assumption; or, when none is configured, how to set one. */
  fire(signal?: AbortSignal): Promise<FireGoal | FireGoalSetup>;
  /** Append a category rule to config.json; resolve then runs in the background (watch /api/version). */
  addRule(rule: CategoryRule): Promise<RuleResult>;
  /** First-run setup (wizard): state, and the steps that store secrets in Keychain or settings in config.json. */
  setup(signal?: AbortSignal): Promise<SetupState>;
  setupGmail(address: string, appPassword: string): Promise<SetupGmailResult>;
  setupIdentity(v: IdentityInput): Promise<SetupIdentityResult>;
  setupSmsCheck(): Promise<SmsState>;
  setupProfile(v: ProfileInput): Promise<SetupOk>;
  setupStatement(key: string, requested: boolean): Promise<SetupOk>;
  setupSync(): Promise<SetupOk>;
}

/** The household view (include_family=1) applies to every request. */
export const household = { on: false };

// Selection (docs/RULINGS.md C1): production builds always use the backend. The synthetic mock is allowed only in
// the dev server, or when the URL explicitly says ?data=mock, and the UI then shows a persistent "Demo data" banner.
// Nothing is remembered across page loads, so a deep link can never leave someone on fake numbers.
export function chooseSource(o: { param: string | null; dev: boolean; env?: string }): "mock" | "http" {
  if (o.param === "mock") return "mock";
  if (o.param === "http") return "http";
  if (o.dev) return o.env === "http" ? "http" : "mock";
  return "http";
}

export function selectedSource(): "mock" | "http" {
  let param: string | null = null;
  try { param = new URLSearchParams(location.search).get("data"); } catch { /* no location (tests) */ }
  return chooseSource({ param, dev: import.meta.env.DEV, env: import.meta.env.VITE_DATA_SOURCE });
}

let current: Promise<DataSource> | null = null;
export function dataSource(): Promise<DataSource> {
  if (!current) current = selectedSource() === "http" ? import("./http").then(m => m.httpSource) : import("./mock").then(m => m.mockSource);
  return current;
}
