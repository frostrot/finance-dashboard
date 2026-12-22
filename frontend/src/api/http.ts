// Backend data source: thin fetches against docs/API.md. Responses are already the generated contract types.
import { ApiError, Unavailable } from "./errors";
import { household, type DataSource, type Filters } from "./source";
import type { RuleResult } from "./types.gen";

type Params = Record<string, string | number | boolean | undefined | null>;
function qs(p: Params) {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== "" && v !== false) u.set(k, v === true ? "1" : String(v));
  if (household.on) u.set("include_family", "1");
  const s = u.toString();
  return s ? `?${s}` : "";
}

async function get<T>(path: string, params: Params = {}, signal?: AbortSignal): Promise<T> {
  const r = await fetch(`/api/${path}${qs(params)}`, { cache: "no-store", signal });
  if (r.ok) return r.json() as Promise<T>;
  let body: { error?: string; missing?: string[]; hint?: string } = {};
  try { body = await r.json(); } catch { /* not JSON */ }
  if (r.status === 503) throw new Unavailable(body.error || "schema unavailable", body.missing || [], body.hint || null);
  throw new ApiError(body.error || `HTTP ${r.status}`, r.status);
}

const f = (filters?: Filters): Params => ({ ...(filters || {}) });

/** Same-origin JSON POST (the server rejects other content types and origins). Secrets go only in the body. */
async function post<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(`/api/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store" });
  let out: Record<string, unknown> = {};
  try { out = await r.json(); } catch { /* not JSON */ }
  if (r.status === 503) throw new Unavailable(String(out.error || "schema unavailable"));
  if (!r.ok) throw new ApiError(String(out.error || (r.status === 404 ? "This step isn’t available on this server yet" : `HTTP ${r.status}`)), r.status);
  return out as T;
}

export const httpSource: DataSource = {
  kind: "http",
  version: s => get("version", {}, s),
  meta: s => get("meta", {}, s),
  system: s => get("system", {}, s),
  overview: (period, s) => get("overview", { period }, s),
  networth: (s, closed) => get("networth", { include_closed: closed ? 1 : undefined }, s),
  history: (step, from, s) => get("networth/history", { step, from }, s),
  moves: s => get("networth/moves", {}, s),
  yearly: (basis, s) => get("networth/yearly", { basis }, s),
  cashflow: (o, s) => get("cashflow", { period: o.period, compare: o.compare, split: o.split, top: o.top, ...f(o.filters) }, s),
  tree: (kind, o, s) => get(kind, { period: o.period, compare: o.compare, levels: o.levels, top: o.top, ...f(o.filters) }, s),
  txns: (filters, o = {}, s) => get("txns", { ...f(filters), limit: o.limit, offset: o.offset, sort: o.sort, dir: o.dir, facets: o.facets === false ? "0" : "1" }, s),
  txn: (id, s) => get(`txns/${id}`, {}, s),
  investments: (group_by, s, closed) => get("investments", { group_by, include_closed: closed ? 1 : undefined }, s),
  holding: (instrument, s) => get("investments/holding", { instrument }, s),
  allocation: s => get("investments/allocation", {}, s),
  tax: s => get("investments/tax", {}, s),
  sips: s => get("investments/sips", {}, s),
  benchmark: s => get("investments/benchmark", {}, s),
  recurring: (o = {}, s) => get("recurring", { status: o.status, days: o.days }, s),
  accounts: (s, closed) => get("accounts", { include_closed: closed ? 1 : undefined }, s),
  liabilities: s => get("liabilities", {}, s),
  review: (period, top, s) => get("review/uncategorised", { period, top }, s),
  fire: s => get("goals/fire", {}, s),
  setup: s => get("setup", {}, s),
  setupGmail: (address, app_password) => post("setup/gmail", { address, app_password }),
  setupIdentity: v => post("setup/identity", v),
  setupSmsCheck: () => post("setup/sms/check", {}),
  setupProfile: v => post("setup/profile", v),
  setupStatement: (key, requested) => post("setup/statements", { key, requested }),
  setupSync: () => post("setup/sync", {}),
  async addRule(rule) {
    // same-origin JSON POST; the server rejects other content types and origins (docs/API.md)
    const r = await fetch("/api/rules/category", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(rule) });
    let body: { error?: string } & Record<string, unknown> = {};
    try { body = await r.json(); } catch { /* not JSON */ }
    if (r.status === 503) throw new Unavailable(String(body.error || "schema unavailable"));
    if (!r.ok) throw new ApiError(String(body.error || (r.status === 404 ? "Saving rules from the dashboard isn’t available yet" : `HTTP ${r.status}`)), r.status);
    return body as unknown as RuleResult;
  },
};
