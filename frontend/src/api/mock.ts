// Synthetic data source: a fictional investor generated deterministically, producing exactly the contract types
// (types.gen.ts) so the UI can be built, demoed and screenshotted without anyone's real data. Every response is
// validated against the backend's pydantic models by scripts/validate-mock.mjs. All names and amounts are invented.
import type {
  Account, Accounts, Allocation, Attention, Card, Cashflow, Facet, Holding, HistoryPoint, Liabilities, Lot, Meta, Metric, MonthRow,
  Moves, MonthStatus, MoveRow, Yearly, YearRow, NetworthHistory, NetworthNode, NetworthTree, Overview, Period, Recurring, Ref, ReturnRow, Returns, Stream, System, Tax, Benchmark, Sips,
  TradeRow, Tree, TreeNode, Txn, TxnDetail, TxnList, Upcoming, Version,
} from "./types.gen";
import type { CashflowOpts, DataSource, Filters, TreeOpts, TxnOpts } from "./source";
import type { CategoryRule } from "./source";
import type { Feed, FireGoal, RuleResult } from "./types.gen";
import type { Review } from "./types.gen";
import type { SetupState } from "./types.gen";
import type { IdentityInput, ProfileInput } from "./source";
import { ApiError } from "./errors";

// ------------------------------------------------------------------ helpers
function rng(seed: number) {
  return () => { seed |= 0; seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
const pad = (n: number) => String(n).padStart(2, "0");
const localIso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const localTs = (d: Date) => `${localIso(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
const NOW = new Date();
const TODAY = new Date(NOW.getFullYear(), NOW.getMonth(), NOW.getDate());
const addDays = (d: Date, n: number) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
const monthOf = (d: Date) => localIso(d).slice(0, 7);
const monthAdd = (m: string, n: number) => { const [y, mo] = m.split("-").map(Number); const d = new Date(y, mo - 1 + n, 1); return monthOf(d); };
const daysIn = (m: string) => { const [y, mo] = m.split("-").map(Number); return new Date(y, mo, 0).getDate(); };
const CUR = monthOf(TODAY);
const START = monthAdd(CUR, -48);
const r2 = (x: number) => Math.round(x * 100) / 100;
const ref = (key: string | null, label: string | null): Ref => ({ key, label });
const ago = (min: number) => localTs(new Date(NOW.getTime() - min * 60000));

// ------------------------------------------------------------------ taxonomy, accounts, rails
const GROUPS = [
  { id: 1, group: "Essentials", kind: "spend", essential: true, categories: ["Groceries", "Rent", "Bills & Utilities", "Health", "Fuel", "Transport"] },
  { id: 2, group: "Lifestyle", kind: "spend", essential: false, categories: ["Food & Dining", "Shopping", "Entertainment", "Travel", "Subscriptions"] },
  { id: 5, group: "People & family", kind: "spend", essential: false, categories: ["Paid to people"] },
  { id: 3, group: "Earned", kind: "income", essential: null, categories: ["Salary"] },
  { id: 4, group: "Other income", kind: "income", essential: null, categories: ["Interest & dividends"] },
];
const CAT_ID: Record<string, number> = {};
const CAT_GROUP: Record<string, (typeof GROUPS)[number]> = {};
let cid = 10;
for (const g of GROUPS) for (const c of g.categories) { CAT_ID[c] = cid++; CAT_GROUP[c] = g; }
const catRef = (c: string): Ref => ref(String(CAT_ID[c]), c);
const groupRef = (c: string): Ref => ref(`g${CAT_GROUP[c].id}`, CAT_GROUP[c].group);
const RAILS: Record<string, string> = { card: "Card", upi: "UPI", neft: "NEFT", nach: "NACH", imps: "IMPS" };
const railRef = (k: string): Ref => ref(k, RAILS[k]);
// like analytics/frame.py: rows without a category land in a config-only group named after their kind
const KIND_GROUP: Record<string, Ref> = {
  spend: ref("g:Unclassified", "Unclassified"), refund: ref("g:Unclassified", "Unclassified"), investment: ref("g:Investments", "Investments"),
  card_payment: ref("g:Card payments", "Card payments"), transfer: ref("g:Own transfers", "Own transfers"), income: ref("g:Other income", "Other income"),
  received_back: ref("g:Received back", "Received back"), family_in: ref("g:Family", "Family"),
};

const ACCTS = [
  { key: "bank:example:1234", label: "Example Bank xx1234", type: "bank" as const, balance: 412345.67, stale: false },
  { key: "bank:second:5678", label: "Second Bank xx5678", type: "bank" as const, balance: 158220.1, stale: false },
  { key: "bank:old:9012", label: "Old Bank xx9012", type: "bank" as const, balance: 2310, stale: true },
  { key: "bank:closed:3456", label: "Closed Bank xx3456", type: "bank" as const, balance: 0, stale: true },
  { key: "card:example:4321", label: "Example CC xx4321", type: "card" as const, balance: 0, stale: false },
  { key: "card:rewards:8765", label: "Rewards CC xx8765", type: "card" as const, balance: 0, stale: false },
];
const [BANK, BANK2, OLD, CLOSED, CARD, CARD2] = ACCTS;
const acctRef = (a: (typeof ACCTS)[number]): Ref => ref(a.key, a.label);

const MERCHANTS: { m: string; cat: string; lo: number; hi: number; perMonth: number; card?: boolean }[] = [
  { m: "EXAMPLE SUPERMART", cat: "Groceries", lo: 400, hi: 3200, perMonth: 5 },
  { m: "QUICK GROCER", cat: "Groceries", lo: 150, hi: 900, perMonth: 6, card: true },
  { m: "CAFE SAMPLE", cat: "Food & Dining", lo: 180, hi: 900, perMonth: 6, card: true },
  { m: "FOOD DELIVERY CO", cat: "Food & Dining", lo: 250, hi: 1100, perMonth: 8, card: true },
  { m: "EXAMPLE FUEL STATION", cat: "Fuel", lo: 1000, hi: 3000, perMonth: 2, card: true },
  { m: "METRO CABS", cat: "Transport", lo: 120, hi: 650, perMonth: 7, card: true },
  { m: "ONLINE STORE", cat: "Shopping", lo: 400, hi: 6000, perMonth: 3, card: true },
  { m: "FASHION OUTLET", cat: "Shopping", lo: 900, hi: 5000, perMonth: 1, card: true },
  { m: "CITY PHARMACY", cat: "Health", lo: 200, hi: 2200, perMonth: 1 },
  { m: "MOVIE HALL", cat: "Entertainment", lo: 300, hi: 1400, perMonth: 1, card: true },
  { m: "TRAVEL BOOKING CO", cat: "Travel", lo: 2500, hi: 18000, perMonth: 0.4, card: true },
  { m: "POWER UTILITY", cat: "Bills & Utilities", lo: 1400, hi: 3800, perMonth: 1 },
];
const SUBS = [{ m: "EXAMPLE STREAMING", amt: 649 }, { m: "MUSIC SERVICE", amt: 119 }, { m: "CLOUD STORAGE", amt: 219 }];
const MERCH_ID = new Map<string, number>();
const merchRef = (m: string): Ref => { if (!MERCH_ID.has(m)) MERCH_ID.set(m, 100 + MERCH_ID.size); return ref(String(MERCH_ID.get(m)), m); };

// ------------------------------------------------------------------ ledger
interface Row extends Txn { _month: string }
function buildLedger(): Row[] {
  const r = rng(7);
  const out: Row[] = [];
  let n = 1;
  const push = (ts: string, a: (typeof ACCTS)[number], direction: "debit" | "credit", amount: number, merchant: string, category: string | null, kind: string, rail: string, extra: Partial<Txn> = {}) => {
    const id = 100000 + n++;
    out.push({
      id, uid: `tx-${id.toString(36)}`, ts, amount, amount_p: Math.round(amount * 100), direction, kind, currency: "INR", amount_orig: null,
      account: acctRef(a), account_type: a.type, group: category ? groupRef(category) : KIND_GROUP[kind] || KIND_GROUP.spend, category: category ? catRef(category) : ref("none", "Uncategorised"),
      merchant: merchRef(merchant), rail: railRef(rail), origin: r() < 0.6 ? "sms" : r() < 0.7 ? "gmail" : "bank_statement",
      internal: kind === "transfer" || kind === "card_payment", link_kind: kind === "card_payment" ? "card_settlement" : kind === "transfer" ? "own_transfer" : null,
      linked_txn_id: null, linked_trade_id: null, refunded: 0, _month: ts.slice(0, 7), ...extra,
    });
  };
  for (let m = monthAdd(START, 6); m <= CUR; m = monthAdd(m, 1)) {
    const last = m === CUR ? TODAY.getDate() : daysIn(m);
    const at = (day: number) => `${m}-${pad(Math.min(day, last))}T${pad(9 + Math.floor(r() * 12))}:${pad(Math.floor(r() * 60))}:00`;
    const yrs = Math.floor((Number(m.slice(0, 4)) * 12 + Number(m.slice(5)) - Number(START.slice(0, 4)) * 12 - Number(START.slice(5))) / 12);
    const growth = 1 + yrs * 0.09;
    const gapMonth = m === monthAdd(CUR, -7);
    if (last >= 1) push(at(1), BANK, "credit", Math.round(185000 * growth), "ACME CORP PAYROLL", "Salary", "income", "neft");
    if (r() < 0.35 && last > 15 && !gapMonth) push(at(15), BANK2, "credit", Math.round(2000 + r() * 9000), "EXAMPLE BANK INTEREST", "Interest & dividends", "income", "neft");
    if (last >= 3) push(at(3), BANK, "debit", 38000, "JANE ROE (LANDLORD)", "Rent", "spend", "upi");
    for (const s of SUBS) if (last >= 8) push(at(8), CARD, "debit", s.amt, s.m, "Subscriptions", "spend", "card");
    for (const mm of MERCHANTS) {
      const k = Math.floor((mm.perMonth * (0.6 + r() * 0.8) + (r() < mm.perMonth % 1 ? 1 : 0)) * last / daysIn(m));
      for (let i = 0; i < k; i++) {
        const acct = mm.card ? (r() < 0.65 ? CARD : CARD2) : gapMonth ? BANK : (r() < 0.8 ? BANK : BANK2);
        push(at(1 + Math.floor(r() * last)), acct, "debit", Math.round(mm.lo + r() * (mm.hi - mm.lo)), mm.m, mm.cat, "spend", acct.type === "card" ? "card" : "upi");
      }
    }
    if (r() < 0.6 && last > 10) push(at(10), BANK, "debit", Math.round(800 + r() * 4000), "UPI PAYMENT 0042", null, "spend", "upi");
    if (r() < 0.7 && last > 16) push(at(16), BANK, "debit", Math.round(1500 + r() * 6000), "JOHN DOE", "Paid to people", "spend", "upi");
    if (r() < 0.4 && last > 18) push(at(18), BANK, "credit", Math.round(500 + r() * 2500), "JOHN DOE", null, "received_back", "upi");
    if (r() < 0.25 && last > 22) push(at(22), BANK2, "credit", 10000, "FAMILY ACCOUNT XX0001", null, "family_in", "imps");
    if (r() < 0.15 && last > 20) push(at(20), CARD, "credit", Math.round(300 + r() * 2000), "ONLINE STORE", "Shopping", "refund", "card");
    if (last >= 6) push(at(6), BANK, "debit", Math.round(60000 * growth), "SIP DEBITS", null, "investment", "nach");
    if (last >= 12) for (const c of [CARD, CARD2]) push(at(12), BANK, "debit", Math.round(18000 + r() * 22000), `${c.label} BILL PAYMENT`, null, "card_payment", "imps");
    if (last >= 25) push(at(25), BANK, "debit", 25000, "SELF TRANSFER", null, "transfer", "imps");
  }
  push(`${localIso(addDays(TODAY, -9))}T19:20:00`, CARD2, "debit", 48999, "ELECTRONICS MEGASTORE", "Shopping", "spend", "card");
  push(`${localIso(addDays(TODAY, -2))}T08:00:00`, CARD, "debit", 1680, "EXAMPLE SOFTWARE INC", "Subscriptions", "spend", "card", { currency: "USD", amount_orig: 20 });
  return out.sort((a, b) => (a.ts < b.ts ? 1 : a.ts > b.ts ? -1 : b.id - a.id));
}

// ------------------------------------------------------------------ investments
interface Inst { key: string; label: string; cls: string; platform: Ref; sip: number; start: number; drift: number; vol: number; p0: number; unitless?: boolean }
const P = (k: string, l: string) => ref(`platform:${k}`, l);
const INSTRUMENTS: Inst[] = [
  { key: "INF000EX0001", label: "Example Nifty 50 Index Fund", cls: "Mutual Funds", platform: P("example mf app", "Example MF App"), sip: 15000, start: 0, drift: 0.12, vol: 0.14, p0: 100 },
  { key: "INF000EX0002", label: "Example Flexi Cap Fund", cls: "Mutual Funds", platform: P("example mf app", "Example MF App"), sip: 10000, start: 0, drift: 0.14, vol: 0.16, p0: 45 },
  { key: "INF000EX0003", label: "Example Midcap Fund", cls: "Mutual Funds", platform: P("example broker", "Example Broker"), sip: 7500, start: 6, drift: 0.17, vol: 0.2, p0: 80 },
  { key: "INF000EX0004", label: "Example Short Duration Debt", cls: "Mutual Funds", platform: P("example mf app", "Example MF App"), sip: 4000, start: 0, drift: 0.07, vol: 0.02, p0: 25 },
  { key: "INE000EX0001", label: "ACMEBANK", cls: "Stocks", platform: P("example broker", "Example Broker"), sip: 6000, start: 3, drift: 0.11, vol: 0.22, p0: 1500 },
  { key: "INE000EX0002", label: "EXAMPLEIT", cls: "Stocks", platform: P("example broker", "Example Broker"), sip: 5000, start: 5, drift: 0.09, vol: 0.25, p0: 1400 },
  { key: "INE000EX0003", label: "DEMOCONSUMER", cls: "Stocks", platform: P("second broker", "Second Broker"), sip: 2500, start: 18, drift: -0.04, vol: 0.28, p0: 3200 },
  { key: "US000EX00001", label: "Example US Total Market ETF", cls: "US Stocks", platform: P("example global app", "Example Global App"), sip: 6000, start: 4, drift: 0.13, vol: 0.18, p0: 18000 },
  { key: "CRYPTO:BTC", label: "Bitcoin", cls: "Crypto", platform: P("example exchange", "Example Exchange"), sip: 1500, start: 8, drift: 0.14, vol: 0.5, p0: 2500000 },
  { key: "IN000SGB0001", label: "Sovereign Gold Bond (Example)", cls: "Gold", platform: P("example broker", "Example Broker"), sip: 4000, start: 0, drift: 0.13, vol: 0.12, p0: 5000 },
  { key: "INF000EX0099", label: "Example Liquid Fund", cls: "Mutual Funds", platform: P("old mf app", "Old MF App"), sip: 5000, start: 0, drift: 0.065, vol: 0.01, p0: 1000 },
  { key: "PPF:PPF", label: "PPF", cls: "PPF", platform: P("example bank", "Example Bank"), sip: 12500, start: 0, drift: 0.071, vol: 0, p0: 1, unitless: true },
  { key: "EPF:EPF", label: "EPF", cls: "EPF", platform: P("epfo", "EPFO"), sip: 14000, start: 0, drift: 0.0825, vol: 0, p0: 1, unitless: true },
];
function buildInvest() {
  const r = rng(42);
  const prices = new Map<string, { date: string; price: number }[]>();
  const trades: TradeRow[] = [];
  let tid = 1;
  const start = new Date(Number(START.slice(0, 4)), Number(START.slice(5)) - 1, 1);
  for (const ins of INSTRUMENTS) {
    const s: { date: string; price: number }[] = [];
    let p = ins.p0;
    for (let d = start; d <= TODAY; d = addDays(d, 1)) {
      p *= Math.exp(ins.drift / 365 + (r() - 0.5) * 2 * ins.vol / Math.sqrt(252) * 1.7);
      s.push({ date: localIso(d), price: r2(p) });
    }
    prices.set(ins.key, s);
    for (let m = ins.start; ; m++) {
      const month = monthAdd(START, m);
      if (month > CUR) break;
      const date = `${month}-05`;
      if (date > localIso(TODAY)) break;
      const px = priceOn(s, date);
      const amt = ins.sip * (1 + Math.floor(m / 12) * 0.1);
      const unitPrice = ins.unitless ? 1 : px;
      trades.push({ id: tid, uid: `tr-${tid++}`, date, type: ins.cls === "Mutual Funds" ? "SIP" : "Buy", units: amt / unitPrice, price: unitPrice, amount: amt,
        instrument: ref(ins.key, ins.label), asset_class: ins.cls, platform: ins.platform, origin: ins.cls === "Mutual Funds" ? "cas" : "tradebook", estimated: false, funded_by_txn_id: null });
    }
    if (ins.label === "Example Liquid Fund") {      // bought for six months on an app since closed, then sold out
      const kept = trades.filter(t => t.instrument.key === ins.key);
      for (const t of kept.slice(6)) trades.splice(trades.indexOf(t), 1);
      const units = kept.slice(0, 6).reduce((a, t) => a + t.units, 0), date = `${monthAdd(START, 7)}-10`, px = priceOn(s, date);
      trades.push({ id: tid, uid: `tr-${tid++}`, date, type: "Sell", units, price: px, amount: units * px, instrument: ref(ins.key, ins.label), asset_class: ins.cls, platform: ins.platform, origin: "cas", estimated: false, funded_by_txn_id: null });
    }
    if (ins.label === "EXAMPLEIT") {
      const date = localIso(addDays(TODAY, -200)), px = priceOn(s, date);
      trades.push({ id: tid, uid: `tr-${tid++}`, date, type: "Sell", units: 20, price: px, amount: 20 * px, instrument: ref(ins.key, ins.label), asset_class: ins.cls, platform: ins.platform, origin: "tradebook", estimated: false, funded_by_txn_id: null });
    }
  }
  trades.sort((a, b) => (a.date < b.date ? 1 : -1));
  return { prices, trades };
}
function priceOn(s: { date: string; price: number }[], date: string) {
  let lo = 0, hi = s.length - 1;
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (s[m].date <= date) lo = m; else hi = m - 1; }
  return s[lo].price;
}
function xirr(flows: [Date, number][]): number | null {
  if (flows.length < 2) return null;
  flows = [...flows].sort((a, b) => a[0].getTime() - b[0].getTime());
  const t0 = flows[0][0].getTime();
  const npv = (rate: number) => flows.reduce((a, [d, v]) => a + v / Math.pow(1 + rate, (d.getTime() - t0) / 864e5 / 365), 0);
  let lo = -0.99, hi = 5;
  if (npv(lo) * npv(hi) > 0) return null;
  for (let i = 0; i < 80; i++) { const m = (lo + hi) / 2; if (npv(lo) * npv(m) <= 0) hi = m; else lo = m; }
  return (lo + hi) / 2;
}

interface Pos { ins: Inst; lots: { date: string; units: number; cost: number }[]; realized: { sell: string; buy: string; units: number; cost: number; proceeds: number }[]; flows: [Date, number][]; trades: TradeRow[] }
function positions(trades: TradeRow[]): Pos[] {
  return INSTRUMENTS.map(ins => {
    const ts = trades.filter(t => t.instrument.key === ins.key).slice().reverse();
    const lots: Pos["lots"] = [], realized: Pos["realized"] = [], flows: [Date, number][] = [];
    for (const t of ts) {
      flows.push([new Date(t.date + "T00:00:00"), t.type === "Sell" ? t.amount : -t.amount]);
      if (t.type !== "Sell") { lots.push({ date: t.date, units: t.units, cost: t.amount }); continue; }
      let left = t.units;
      while (left > 1e-9 && lots.length) {
        const l = lots[0], u = Math.min(left, l.units), c = l.cost * u / l.units;
        realized.push({ sell: t.date, buy: l.date, units: u, cost: c, proceeds: t.amount * u / t.units });
        l.units -= u; l.cost -= c; left -= u;
        if (l.units < 1e-9) lots.shift();
      }
    }
    return { ins, lots, realized, flows, trades: ts.slice().reverse() };
  });
}

// ------------------------------------------------------------------ the database
function build() {
  const ledger = buildLedger();
  const { prices, trades } = buildInvest();
  const pos = positions(trades);
  const today = localIso(TODAY);
  const ltDays = (cls: string) => (["Mutual Funds", "Stocks", "Gold"].includes(cls) ? 365 : cls === "US Stocks" || cls === "Crypto" ? 730 : null);
  const hold = pos.map(p => {
    const units = p.lots.reduce((a, l) => a + l.units, 0), cost = p.lots.reduce((a, l) => a + l.cost, 0);
    const series = prices.get(p.ins.key)!;
    const px = p.ins.unitless ? null : series[series.length - 1].price, prev = p.ins.unitless ? null : series[series.length - 2].price;
    const value = p.ins.unitless ? p.lots.reduce((a, l) => a + l.cost * Math.pow(1 + p.ins.drift, (TODAY.getTime() - new Date(l.date).getTime()) / 864e5 / 365), 0) : units * px!;
    let st = 0, lt = 0;
    const ld = ltDays(p.ins.cls);
    for (const l of p.lots) if (px) { const g = l.units * px - l.cost; if (ld && (TODAY.getTime() - new Date(l.date).getTime()) / 864e5 > ld) lt += g; else st += g; }
    const stale = p.ins.label === "DEMOCONSUMER";
    return { p, units, cost, value, px, st, lt, day: px && prev ? (px - prev) * units : 0, stale, priceDate: stale ? localIso(addDays(TODAY, -9)) : today,
      xirr: xirr([...p.flows, [TODAY, value]]), first: p.lots[0]?.date || today };
  }).filter(h => h.value > 1);
  const investments = hold.reduce((a, h) => a + h.value, 0), invested = hold.reduce((a, h) => a + h.cost, 0);

  // accounts and cards
  const stmtDate = localIso(addDays(TODAY, -Math.max(3, TODAY.getDate() - 2)));
  const lastTs = (k: string) => ledger.find(t => t.account.key === k)?.ts || `${today}T00:00:00`;
  const cardSpentSince = (k: string) => ledger.filter(t => t.account.key === k && t.ts > stmtDate && t.direction === "debit").reduce((a, t) => a + t.amount, 0);
  const banks: Account[] = [BANK, BANK2, OLD, CLOSED].map(a => {
    const ts = a === OLD || a === CLOSED ? `${localIso(addDays(TODAY, -420))}T18:05:00` : lastTs(a.key);
    const since = ledger.filter(t => t.account.key === a.key && t.ts.slice(0, 10) > stmtDate).length;
    return { account_id: ACCTS.indexOf(a) + 1, account_key: a.key, account: a.label, account_type: "bank", owner: "self", balance: a.balance, as_of: ts, ts,
      days_since_update: Math.round((TODAY.getTime() - new Date(ts.slice(0, 10)).getTime()) / 864e5), stale: a.stale,
      anchor: { kind: a === OLD ? "alert" : "statement", ts: a === OLD ? ts : `${stmtDate}T23:59:59`, balance: r2(a.balance - (a === OLD ? 0 : since * 900)), txns_since: a === OLD ? 0 : since, error: a === BANK ? 412.5 : null } };
  });
  const due1 = localIso(addDays(TODAY, 4)), due2 = localIso(addDays(TODAY, -6));
  const cardRows: Card[] = [[CARD, 34218.4, 1711, 0, due1, 300000], [CARD2, 0, 0, 21890, due2, 150000]].map(([a, billed, min, paid, due, limit]) => {
    const acc = a as (typeof ACCTS)[number];
    const unbilled = cardSpentSince(acc.key), outstanding = (billed as number) + unbilled;
    const ts = lastTs(acc.key);
    return { account_id: ACCTS.indexOf(acc) + 1, account_key: acc.key, account: acc.label, account_type: "card", owner: "self", balance: outstanding, as_of: ts, ts,
      days_since_update: Math.round((TODAY.getTime() - new Date(ts.slice(0, 10)).getTime()) / 864e5), stale: false, anchor: null,
      statement_due: (billed as number) || (paid as number), billed: billed as number, unbilled, statement_date: stmtDate, due_date: due as string, min_due: (min as number) || null,
      credit_limit: limit as number, paid: paid as number, paid_from: (paid as number) ? BANK.label : null, cycle_status: (paid as number) ? "paid" : "due",
      outstanding, due_date_estimated: false, days_to_due: Math.round((new Date(due as string).getTime() - TODAY.getTime()) / 864e5), overdue_risk: false,
      limit: limit as number, utilisation: outstanding / (limit as number) };
  });
  const cash = banks.reduce((a, b) => a + b.balance, 0), cardOut = cardRows.reduce((a, c) => a + c.outstanding, 0);

  // months
  const months: MonthStatus[] = [];
  for (let m = monthAdd(CUR, -23); m <= CUR; m = monthAdd(m, 1)) {
    const rows = ledger.filter(t => t._month === m).length;
    const gap = m === monthAdd(CUR, -7);
    months.push({ month: m, rows, status: m === CUR ? "partial" : rows === 0 ? "missing" : gap ? "gaps" : "complete", gaps: gap ? [acctRef(BANK2)] : [] });
  }
  const monthStatus = (m: string) => months.find(x => x.month === m) || { month: m, rows: 0, status: "missing" as const, gaps: [] };
  const closedPos = pos.filter(p => p.trades.length && p.lots.reduce((a, l) => a + l.units, 0) < 1e-9);
  return { ledger, trades, prices, pos, hold, closedPos, investments, invested, banks, cardRows, cash, cardOut, months, monthStatus, today, ltDays };
}
let cache: ReturnType<typeof build> | null = null;
const db = () => (cache ||= build());
let VERSION = `mock-${NOW.getTime().toString(36)}`;
const wait = <T,>(v: T, ms = 90) => new Promise<T>(res => setTimeout(() => res(v), ms));

// ------------------------------------------------------------------ periods
function resolvePeriod(p = "12m", from?: string, to?: string): Period & { monthsList: string[] } {
  let a: string, b: string, label: string;
  if (from && to) { a = from.slice(0, 7); b = to.slice(0, 7); label = `${from} to ${to}`; }
  else if (p === "this_month") { a = b = CUR; label = "this month"; }
  else if (p === "last_month") { a = b = monthAdd(CUR, -1); label = "last month"; }
  else if (/^\d+m$/.test(p)) { const n = Number(p.slice(0, -1)); a = monthAdd(CUR, -(n - 1)); b = CUR; label = `last ${n} months`; }
  else if (/^\d{4}-\d{2}$/.test(p)) { a = b = p; label = new Date(p + "-01T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" }); }
  else if (p === "all") { a = monthAdd(START, 6); b = CUR; label = "all time"; }
  else { a = monthAdd(CUR, -11); b = CUR; label = "last 12 months"; }
  const list: string[] = [];
  for (let m = a; m <= b; m = monthAdd(m, 1)) list.push(m);
  const last = b === CUR ? localIso(TODAY) : `${b}-${pad(daysIn(b))}`;
  return { from: from || `${a}-01`, to: to || last, label, months: list.length, partial: b === CUR, monthsList: list };
}
const stripPeriod = ({ monthsList: _m, ...p }: ReturnType<typeof resolvePeriod>): Period => p;

// ------------------------------------------------------------------ ledger queries
const DIMS = ["month", "group", "category", "merchant", "account", "rail", "kind", "account_type"] as const;
type Dim = (typeof DIMS)[number];
const keyOf = (t: Row, d: Dim): string => d === "month" ? t._month : d === "kind" ? t.kind : d === "account_type" ? t.account_type : (t[d] as Ref).key ?? "none";
const labelOfDim = (t: Row, d: Dim): string | null => d === "month" ? t._month : d === "kind" || d === "account_type" ? keyOf(t, d) : (t[d] as Ref).label;
function matches(t: Row, f: Filters, skip?: Dim) {
  for (const d of DIMS) { const v = f[d as keyof Filters]; if (v && d !== skip && keyOf(t, d) !== v) return false; }
  if (f.direction && t.direction !== f.direction) return false;
  if (f.from && t.ts.slice(0, 10) < f.from) return false;
  if (f.to && t.ts.slice(0, 10) > f.to) return false;
  if (f.min && t.amount < Number(f.min)) return false;
  if (f.max && t.amount > Number(f.max)) return false;
  if (f.q) { const q = f.q.toLowerCase(); if (![t.merchant.label, t.category.label, t.account.label].some(s => (s || "").toLowerCase().includes(q))) return false; }
  return true;
}
function facet(rows: Row[], d: Dim): Facet[] {
  const m = new Map<string, Facet>();
  for (const t of rows) { const k = keyOf(t, d); const f = m.get(k) || { key: k, label: labelOfDim(t, d), n: 0, debit: 0, credit: 0 }; f.n++; if (t.direction === "debit") f.debit += t.amount; else f.credit += t.amount; m.set(k, f); }
  const out = [...m.values()];
  return d === "month" ? out.sort((a, b) => (a.key < b.key ? -1 : 1)) : out.sort((a, b) => b.debit - a.debit || b.n - a.n).slice(0, 40);
}
const publicTxn = ({ _month, ...t }: Row): Txn => t;

// ------------------------------------------------------------------ cash flow
function monthRow(m: string, rows: Row[]): MonthRow {
  const { trades, monthStatus } = db();
  const inc = rows.filter(t => t.kind === "income").reduce((a, t) => a + t.amount, 0);
  const gross = rows.filter(t => t.kind === "spend").reduce((a, t) => a + t.amount, 0);
  const refunds = rows.filter(t => t.kind === "refund").reduce((a, t) => a + t.amount, 0);
  const receivedBack = rows.filter(t => t.kind === "received_back").reduce((a, t) => a + t.amount, 0);
  const familyIn = rows.filter(t => t.kind === "family_in").reduce((a, t) => a + t.amount, 0);
  const spend = gross - refunds - receivedBack;      // docs/API.md: net spend = gross - refunds - received back
  const ess = rows.filter(t => t.kind === "spend" && t.group.key === "g1").reduce((a, t) => a + t.amount, 0);
  const inv = trades.filter(t => t.date.startsWith(m) && t.type !== "Sell").reduce((a, t) => a + t.amount, 0);
  const red = trades.filter(t => t.date.startsWith(m) && t.type === "Sell").reduce((a, t) => a + t.amount, 0);
  const st = monthStatus(m);
  return { month: m, income: inc, gross_spend: gross, refunds, spend, essential_spend: ess, savings: inc - spend, savings_rate: inc >= 20000 ? Math.max(-1, (inc - spend) / inc) : null,
    invested: inv, redeemed: red, net_invested: inv - red, payroll_invested: 0, unallocated: inc - spend - (inv - red), txn_count: rows.length, status: st.status, gaps: st.gaps,
    received_back: receivedBack, family_in: familyIn };
}
function cashflow(o: CashflowOpts): Cashflow {
  const per = resolvePeriod(o.period);
  const f = o.filters || {};
  const rows = db().ledger.filter(t => matches(t, f));
  const series = per.monthsList.map(m => monthRow(m, rows.filter(t => t._month === m)));
  const totals = (ser: MonthRow[]) => {
    const s = (k: keyof MonthRow) => ser.reduce((a, x) => a + (x[k] as number), 0);
    const inc = s("income"), sp = s("spend");
    return { income: inc, spend: sp, savings: inc - sp, savings_rate: inc ? (inc - sp) / inc : null, invested: s("invested"), redeemed: s("redeemed"), net_invested: s("net_invested"),
      refunds: s("refunds"), received_back: s("received_back"), family_in: s("family_in"),
      payroll_invested: 0, essential_spend: s("essential_spend"), unallocated: s("unallocated"), months: ser.length, complete_months: ser.filter(x => x.status === "complete").length };
  };
  let compare: Cashflow["compare"] = null;
  if (o.compare) {
    const shift = o.compare === "yoy" ? 12 : per.months;
    const cm = per.monthsList.map(m => monthAdd(m, -shift));
    const cser = cm.map(m => monthRow(m, rows.filter(t => t._month === m)));
    compare = { mode: o.compare, period: { from: `${cm[0]}-01`, to: `${cm[cm.length - 1]}-${pad(daysIn(cm[cm.length - 1]))}`, label: o.compare === "yoy" ? "a year earlier" : "previous period", months: cm.length, partial: false }, totals: totals(cser) };
  }
  return { period: stripPeriod(per), filters: f as Record<string, string>, series, totals: totals(series), compare, split: null,
    note: Object.keys(f).length ? "invested and redeemed come from the trade ledger and ignore transaction filters" : null };
}

// ------------------------------------------------------------------ trees
const BUDGET: Record<string, number> = { "Food & Dining": 9000, Groceries: 12000, Shopping: 15000, Transport: 4000 };
function tree(kind: "spending" | "income", o: TreeOpts): Tree {
  const per = resolvePeriod(o.period);
  const levels = (o.levels || "group,category,merchant").split(",") as Dim[];
  const top = o.top ?? 8;
  const want = kind === "spending" ? ["spend", "refund", "received_back"] : ["income"];
  const base = o.filters || {};
  const inWindow = (t: Row, months: string[]) => months.includes(t._month) && want.includes(t.kind) && matches(t, base);
  const rows = db().ledger.filter(t => inWindow(t, per.monthsList));
  const prevMonths = per.monthsList.map(m => monthAdd(m, -per.months));
  const prevRows = db().ledger.filter(t => inWindow(t, prevMonths));
  const signed = (t: Row) => (t.kind === "refund" || t.kind === "received_back" ? -t.amount : t.amount);
  const sum = (rs: Row[]) => rs.reduce((a, t) => a + signed(t), 0);
  const window = { from: per.from, to: per.to };
  const total = sum(rows);
  const node = (id: string, level: string, key: string, label: string | null, rs: Row[], prs: Row[], parent: number | null, filters: Record<string, string>, depth: number, extra: Partial<TreeNode> = {}): TreeNode => {
    const value = r2(sum(rs)), prev = r2(sum(prs));
    const n: TreeNode = { id, level, key, label, value_p: Math.round(value * 100), value, count: rs.length, share: parent ? value / parent : null, share_total: total ? value / total : null,
      filters: { ...filters, kind: kind === "spending" ? "spend" : "income" }, compare: { prev: prs.length || rs.length ? { value: prev, delta: r2(value - prev), delta_pct: prev ? (value - prev) / prev : null } : null }, ...extra };
    if (depth < levels.length) {
      const dim = levels[depth];
      const groups = new Map<string, Row[]>();
      // refunds and money received back from people are negative groups that net against spend
      const NEG: Record<string, [string, string]> = { refund: ["refunds", "Refunds"], received_back: ["received_back", "Received back"] };
      for (const t of rs) { const k = depth === 0 && NEG[t.kind] ? NEG[t.kind][0] : keyOf(t, dim); groups.set(k, [...(groups.get(k) || []), t]); }
      let kids = [...groups].map(([k, g]) => {
        const neg = Object.values(NEG).find(n => n[0] === k);
        const lab = neg ? neg[1] : labelOfDim(g[0], dim);
        const childFilters = neg ? { ...filters } : { ...filters, [dim]: k };
        const budget = dim === "category" ? (BUDGET[lab || ""] ? BUDGET[lab || ""] * per.months : null) : null;
        return node(`${id}/${k}`, neg ? "group" : dim, k, lab, g, prs.filter(t => (neg ? NEG[t.kind]?.[0] === k : keyOf(t, dim) === k && !NEG[t.kind])), value, childFilters, neg ? levels.length : depth + 1,
          budget ? { budget, budget_used: sum(g) / budget } : {});
      }).sort((a, b) => b.value - a.value);
      if (dim !== "month" && kids.length > top) {
        const kept = kids.slice(0, top), rest = kids.slice(top);
        const restValue = r2(rest.reduce((a, k) => a + k.value, 0));
        kept.push({ id: `${id}/others`, level: dim, key: "others", label: `${rest.length} others`, value_p: Math.round(restValue * 100), value: restValue, count: rest.reduce((a, k) => a + k.count, 0),
          share: value ? restValue / value : null, share_total: total ? restValue / total : null, filters: { ...filters, kind: kind === "spending" ? "spend" : "income" }, compare: null,
          others: true, excluded_keys: kept.map(k => k.key), children: null });
        kids = kept;
      }
      // groups carry the sum of their categories' budgets
      if (dim === "group") for (const k of kids) { const b = (k.children || []).reduce((a, c) => a + (c.budget || 0), 0); if (b) { k.budget = b; k.budget_used = k.value / b; } }
      n.children = kids;
    }
    return n;
  };
  return { period: stripPeriod(per), levels, filters: base as Record<string, string>, compare: { prev: { from: `${prevMonths[0]}-01`, to: `${prevMonths[prevMonths.length - 1]}-${pad(daysIn(prevMonths[prevMonths.length - 1]))}` } },
    tree: node("total", "total", "total", "Total", rows, prevRows, null, window, 0) };
}

// ------------------------------------------------------------------ investments
const PERF_BASIS = "all flows of every instrument ever held under this node + current value";
function perf(hs: ReturnType<typeof db>["hold"], extraFlows: [Date, number][] = []) {
  const value = hs.reduce((a, h) => a + h.value, 0), invested = hs.reduce((a, h) => a + h.cost, 0);
  const flows = [...hs.flatMap(h => h.p.flows), ...extraFlows, [TODAY, value] as [Date, number]];
  const x = xirr(flows);
  return { value, invested, gain: value - invested, gain_pct: invested ? (value - invested) / invested : null, xirr: x, xirr_basis: PERF_BASIS, annualised: true, xirr_reliable: x != null,
    day_change: hs.reduce((a, h) => a + h.day, 0), st_gain: hs.reduce((a, h) => a + h.st, 0), lt_gain: hs.reduce((a, h) => a + h.lt, 0), count: hs.length,
    first_flow: hs.map(h => h.first).sort()[0] || null };
}
function networth(includeClosed = false): NetworthTree {
  const d = db();
  const byClass = new Map<string, typeof d.hold>();
  for (const h of d.hold) byClass.set(h.p.ins.cls, [...(byClass.get(h.p.ins.cls) || []), h]);
  const target: Record<string, number> = { "Mutual Funds": 0.45, Stocks: 0.15, "US Stocks": 0.1, Crypto: 0.03, Gold: 0.07, PPF: 0.05, EPF: 0.08, Cash: 0.05 };
  const assets = d.investments + d.cash;
  const classes: NetworthNode[] = [...byClass].map(([cls, hs]) => {
    const byPlat = new Map<string, typeof hs>();
    for (const h of hs) byPlat.set(h.p.ins.platform.key!, [...(byPlat.get(h.p.ins.platform.key!) || []), h]);
    const cp = perf(hs);
    return {
      id: cls, level: "class", key: cls, label: cls, ...cp, share: cp.value / d.investments, share_total: cp.value / assets, allocation_pct: cp.value / assets, target: target[cls] ?? null,
      drift: target[cls] != null ? cp.value / assets - target[cls] : null, change_30d: cp.value * 0.012, change_1y: cp.value * 0.11, drill: { class: cls },
      children: [...byPlat].map(([pk, phs]) => {
        const pp = perf(phs);
        return { id: `${cls}/${pk}`, level: "platform", key: pk, label: phs[0].p.ins.platform.label!, ...pp, share: pp.value / cp.value, share_total: pp.value / assets, drill: { class: cls, platform: pk },
          children: phs.map(h => {
            const ip = perf([h]);
            return { id: `${cls}/${pk}/${h.p.ins.key}`, level: "instrument", key: h.p.ins.key, label: h.p.ins.label, ...ip, share: ip.value / pp.value, share_total: ip.value / assets,
              units: h.p.ins.unitless ? 1 : h.units, price: h.px, price_date: h.priceDate, stale: h.stale, drill: { instrument: h.p.ins.key }, children: null };
          }).sort((a, b) => b.value - a.value) };
      }).sort((a, b) => b.value - a.value),
    };
  }).sort((a, b) => b.value - a.value);
  const cashNode: NetworthNode = { id: "Cash", level: "class", key: "Cash", label: "Cash", value: d.cash, share_total: d.cash / assets, allocation_pct: d.cash / assets, target: 0.05, drift: d.cash / assets - 0.05, drill: { class: "Cash" },
    children: d.banks.map(b => ({ id: `Cash/${b.account_key}`, level: "account", key: b.account_key!, label: b.account, value: b.balance, share: b.balance / d.cash, share_total: b.balance / assets, as_of: b.as_of, stale: b.stale, drill: { account: b.account_key }, children: null })) };
  const cardsNode: NetworthNode = { id: "Credit cards", level: "class", key: "Credit cards", label: "Credit cards", value: -d.cardOut, liability: true, drill: { page: "accounts" },
    children: d.cardRows.map(c => ({ id: `Credit cards/${c.account_key}`, level: "account", key: c.account_key!, label: c.account, value: -c.outstanding, liability: true, as_of: c.as_of, stale: c.stale, drill: { account: c.account_key }, children: null })) };
  const all = perf(d.hold);
  const closedPlatforms = returns("platform", true).rows.filter(r => r.value === 0);
  if (includeClosed) for (const cp of closedPlatforms) {
    const p = d.closedPos.find(x => x.ins.platform.key === cp.key)!;
    classes.find(c => c.key === p.ins.cls)?.children?.push({ id: `${p.ins.cls}/${cp.key}`, level: "platform", key: cp.key, label: cp.label, value: 0, invested: 0, gain: 0, share: 0, share_total: 0, drill: { class: p.ins.cls, platform: cp.key }, children: [] });
  }
  return { id: "total", level: "total", key: "total", label: "Net worth", ...all, value: assets - d.cardOut, drill: null, children: [...classes, cashNode, cardsNode],
    hidden_closed: includeClosed ? 0 : closedPlatforms.length,
    assets, liabilities: d.cardOut, investments: d.investments, cash: d.cash, day_change: all.day_change, asof: localTs(NOW) };
}
function history(): NetworthHistory {
  const d = db();
  const points: HistoryPoint[] = [];
  const start = new Date(Number(START.slice(0, 4)), Number(START.slice(5)) - 1, 1);
  for (let day = start; day <= TODAY; day = addDays(day, 7)) {
    const date = localIso(day), classes: Record<string, number> = {};
    let inv = 0, val = 0;
    for (const p of d.pos) {
      const ts = d.trades.filter(t => t.instrument.key === p.ins.key && t.date <= date);
      if (!ts.length) continue;
      const units = ts.reduce((a, t) => a + (t.type === "Sell" ? -t.units : t.units), 0);
      const cost = ts.reduce((a, t) => a + (t.type === "Sell" ? -t.amount : t.amount), 0);
      const v = p.ins.unitless ? ts.reduce((a, t) => a + (t.type === "Sell" ? 0 : t.amount * Math.pow(1 + p.ins.drift, (day.getTime() - new Date(t.date).getTime()) / 864e5 / 365)), 0) : units * priceOn(d.prices.get(p.ins.key)!, date);
      classes[p.ins.cls] = (classes[p.ins.cls] || 0) + v; inv += cost; val += v;
    }
    const snap = day >= addDays(TODAY, -180);
    points.push({ date, value: val, invested: inv, gain: val - inv, classes, cash: snap ? d.cash : null, card_outstanding: snap ? d.cardOut : null, net_worth: snap ? val + d.cash - d.cardOut : null });
  }
  return { points, step: "week", materialized: true, classes: [...new Set(INSTRUMENTS.map(i => i.cls))] };
}
function returns(by: "class" | "platform" | "instrument", includeClosed = false): Returns {
  const d = db();
  // closed: a platform or instrument with nothing left (docs/API.md "Closed items"); classes here always hold something
  const openPlatforms = new Set(d.hold.map(h => h.p.ins.platform.key));
  const closedRows: ReturnRow[] = by === "class" ? [] : by === "instrument"
    ? d.closedPos.map(p => ({ key: p.ins.key, label: p.ins.label, value: 0, invested: 0, gain: 0, gain_pct: null, xirr: xirr([...p.flows, [TODAY, 0]]), xirr_basis: PERF_BASIS, annualised: true, xirr_reliable: true, share: 0,
        class: p.ins.cls, platform: p.ins.platform, units: 0, price: null, avg_cost: 0, held_days: 0, stale: false, held: false }))
    : [...new Map(d.closedPos.filter(p => !openPlatforms.has(p.ins.platform.key)).map(p => [p.ins.platform.key!, { key: p.ins.platform.key!, label: p.ins.platform.label!, value: 0, invested: 0, gain: 0, gain_pct: null, xirr: null, xirr_basis: PERF_BASIS, annualised: true, xirr_reliable: false, share: 0 } as ReturnRow])).values()];
  const groups = new Map<string, typeof d.hold>();
  const keyF = (h: (typeof d.hold)[number]) => by === "class" ? h.p.ins.cls : by === "platform" ? h.p.ins.platform.key! : h.p.ins.key;
  for (const h of d.hold) groups.set(keyF(h), [...(groups.get(keyF(h)) || []), h]);
  const rows: ReturnRow[] = [...groups].map(([k, hs]) => {
    const pp = perf(hs), h = hs[0];
    const base: ReturnRow = { key: k, label: by === "class" ? k : by === "platform" ? h.p.ins.platform.label! : h.p.ins.label, share: pp.value / d.investments, ...pp };
    if (by !== "instrument") return base;
    return { ...base, class: h.p.ins.cls, platform: h.p.ins.platform, units: h.p.ins.unitless ? 1 : h.units, price: h.px, price_date: h.priceDate,
      avg_cost: h.p.ins.unitless ? h.cost : h.cost / h.units, held_days: Math.round((TODAY.getTime() - new Date(h.first).getTime()) / 864e5), stale: h.stale, held: true };
  }).sort((a, b) => b.value - a.value);
  const t = perf(d.hold);
  return { group_by: by, rows: includeClosed ? [...rows, ...closedRows] : rows, hidden_closed: includeClosed ? 0 : closedRows.length, total: { value: t.value, invested: t.invested, gain: t.gain, gain_pct: t.gain_pct, xirr: t.xirr, day_change: t.day_change, xirr_basis: PERF_BASIS, xirr_reliable: true } };
}
function holding(key: string): Holding {
  const d = db();
  const h = d.hold.find(x => x.p.ins.key === key);
  const p = d.pos.find(x => x.ins.key === key);
  if (!p) return { key, label: key, class: null, holding: null, lots: [], realized: [], long_term_after_days: null, trades: [], prices: [] };
  const ld = d.ltDays(p.ins.cls);
  const lots: Lot[] = p.lots.map(l => {
    const held = Math.round((TODAY.getTime() - new Date(l.date).getTime()) / 864e5);
    const value = h?.px ? l.units * h.px : null;
    return { date: l.date, units: l.units, cost: l.cost, cost_per_unit: l.units ? l.cost / l.units : null, value, gain: value != null ? value - l.cost : null, held_days: held,
      term: ld == null ? null : held > ld ? "long" : "short", days_to_long_term: ld == null || held > ld ? null : ld - held };
  });
  const row = returns("instrument").rows.find(r => r.key === key) || null;
  const since = localIso(addDays(TODAY, -3 * 365));
  return { key, label: p.ins.label, class: p.ins.cls, holding: row as Record<string, unknown> | null, lots, long_term_after_days: ld,
    realized: p.realized.map(r => ({ sell_date: r.sell, buy_date: r.buy, units: r.units, cost: r.cost, proceeds: r.proceeds, gain: r.proceeds - r.cost, term: ld && (new Date(r.sell).getTime() - new Date(r.buy).getTime()) / 864e5 > ld ? "long" : "short" })),
    trades: p.trades, prices: p.ins.unitless ? [] : (d.prices.get(key) || []).filter(x => x.date >= since) };
}
function tax(): Tax {
  const d = db();
  const fy = (date: string) => { const y = Number(date.slice(0, 4)), m = Number(date.slice(5, 7)); const s = m >= 4 ? y : y - 1; return `FY${pad(s % 100)}-${pad((s + 1) % 100)}`; };
  const realized = new Map<string, { fy: string; st: number; lt: number; proceeds: number }>();
  for (const p of d.pos) for (const r of p.realized) {
    const k = fy(r.sell), cur = realized.get(k) || { fy: k, st: 0, lt: 0, proceeds: 0 };
    const ld = d.ltDays(p.ins.cls);
    if (ld && (new Date(r.sell).getTime() - new Date(r.buy).getTime()) / 864e5 > ld) cur.lt += r.proceeds - r.cost; else cur.st += r.proceeds - r.cost;
    cur.proceeds += r.proceeds; realized.set(k, cur);
  }
  const st = d.hold.reduce((a, h) => a + Math.max(0, h.st), 0), lt = d.hold.reduce((a, h) => a + Math.max(0, h.lt), 0);
  return { fy: fy(d.today), realized: [...realized.values()].sort((a, b) => (a.fy < b.fy ? -1 : 1)), tax_if_sold_today: Math.max(0, lt - 125000) * 0.125 + st * 0.2, ltcg_exemption_left: 102350,
    by_investor: [{ investor: null, tax: Math.max(0, lt - 125000) * 0.125 + st * 0.2, exemption_left: 102350, harvestable: Math.min(lt, 102350), lt, st }],
    unrealised: { st, lt }, harvestable_ltcg: Math.min(lt, 102350),
    harvest_candidates: d.hold.filter(h => h.lt > 0).slice(0, 4).map(h => ({ key: h.p.ins.key, label: h.p.ins.label, class: h.p.ins.cls, platform: h.p.ins.platform.label, lt_gain: h.lt })),
    loss_candidates: d.hold.filter(h => h.value < h.cost).map(h => ({ key: h.p.ins.key, label: h.p.ins.label, loss: h.value - h.cost })), turning_long_term: [] };
}
function sips(): Sips {
  const months = Array.from({ length: 12 }, (_, i) => monthAdd(CUR, i - 12));
  const rows: Sips["rows"] = INSTRUMENTS.filter(x => x.sip > 0).slice(0, 4).map((x, i) => {
    const missed = i === 2 ? [months[4]] : [];
    return { key: x.key, label: x.label, class: x.cls, platform: x.platform, status: i === 3 ? "stopped" : "active", first: `${START}-05`, last: `${months[11]}-05`, count: 12 - missed.length,
      monthly_amount: x.sip, total: x.sip * (12 - missed.length), months_expected_12m: 12, months_hit_12m: 12 - missed.length, consistency_12m: (12 - missed.length) / 12, missed_months_12m: missed,
      step_up: i === 0 ? 0.1 : 0, calendar_12m: months.map(m => ({ month: m, amount: missed.includes(m) ? 0 : x.sip })) };
  });
  const active = rows.filter(r => r.status === "active");
  return { rows, active: active.length, monthly_commitment: active.reduce((s, r) => s + r.monthly_amount, 0), consistency_12m: 0.97 };
}

function benchmark(): Benchmark {
  const rows = returns("class").rows.filter(r => ["Mutual Funds", "Stocks", "US Stocks", "Gold", "Crypto"].includes(r.label))
    .map((r, i) => ({ class: r.label, value: r.value, xirr: r.xirr ?? null, benchmark_value: r.value * (1.04 - i * 0.05), benchmark_xirr: r.xirr != null ? r.xirr + 0.012 - i * 0.015 : null, since: "2024-01-05" }));
  const value = rows.reduce((a, r) => a + r.value, 0);
  return { available: true, name: "Nifty 50 index fund", as_of: db().today, rows,
    total: { class: "All of these", value, xirr: 0.121, benchmark_value: value * 0.99, benchmark_xirr: 0.117, since: "2024-01-05" } };
}
function allocation(): Allocation {
  const n = networth();
  const rows = (n.children || []).filter(c => !c.liability).map(c => {
    const pct = (c.allocation_pct as number) ?? 0, target = (c.target as number | null) ?? null, drift = target != null ? pct - target : null;
    return { class: c.label, value: c.value, pct, target, drift, off_target: drift != null && Math.abs(drift) > 0.05, rebalance_amount: drift != null ? -drift * n.assets : null };
  });
  return { total: n.assets, band: 0.05, has_targets: rows.some(r => r.target != null), rows, targets_sum: rows.reduce((a, r) => a + (r.target || 0), 0), untargeted: rows.filter(r => r.target == null).map(r => r.class), max_drift: Math.max(...rows.map(r => Math.abs(r.drift || 0))) };
}

// ------------------------------------------------------------------ recurring, accounts
function recurring(): Recurring {
  const d = db();
  const next = (day: number) => { const t = new Date(TODAY.getFullYear(), TODAY.getMonth() + (TODAY.getDate() >= day ? 1 : 0), day); return localIso(t); };
  const mk = (merchant: string, type: string, category: string, account: (typeof ACCTS)[number], amount: number, day: number, direction: "debit" | "credit", period = "monthly"): Stream => {
    const m = merchRef(merchant), c = catRef(category);
    const uids = d.ledger.filter(t => t.merchant.key === m.key).slice(0, 24).map(t => t.uid!);
    return { key: `${direction}:m${m.key}:${account.key}:${period}`, merchant, merchant_id: Number(m.key), direction, type, category: c, category_id: CAT_ID[category], group: CAT_GROUP[category].group,
      account: acctRef(account), account_id: ACCTS.indexOf(account) + 1, rail: account.type === "card" ? "card" : "upi", period, period_days: period === "monthly" ? 30 : 365,
      amount, amount_p: Math.round(amount * 100), last_amount: amount, last_amount_p: Math.round(amount * 100), amount_change: merchant === "EXAMPLE STREAMING" ? 150 : 0, count: uids.length,
      first: d.ledger.filter(t => t.merchant.key === m.key).at(-1)?.ts.slice(0, 10) || d.today, last: d.ledger.find(t => t.merchant.key === m.key)?.ts.slice(0, 10) || d.today,
      next: next(day), status: "active", monthly_equiv: period === "monthly" ? amount : amount / 12, annual: period === "monthly" ? amount * 12 : amount, txn_uids: uids,
      filters: { merchant: m.key!, account: account.key, direction } };
  };
  const streams = [
    mk("ACME CORP PAYROLL", "income", "Salary", BANK, 185000 * 1.27, 1, "credit"),
    mk("JANE ROE (LANDLORD)", "rent", "Rent", BANK, 38000, 3, "debit"),
    ...SUBS.map(s => mk(s.m, "subscription", "Subscriptions", CARD, s.amt, 8, "debit")),
    mk("POWER UTILITY", "bill", "Bills & Utilities", BANK, 2600, 18, "debit"),
  ];
  const upcoming: Upcoming[] = streams.filter(s => s.next && s.next <= localIso(addDays(TODAY, 35))).map(s => ({ date: s.next!, merchant: s.merchant, amount: s.amount, direction: s.direction, type: s.type, stream: s.key }))
    .sort((a, b) => (a.date < b.date ? -1 : 1));
  const out = streams.filter(s => s.direction === "debit");
  return { streams, materialized: true, upcoming, summary: { active: streams.length, stopped: 0, committed_monthly_out: out.reduce((a, s) => a + s.monthly_equiv, 0), recurring_monthly_in: 185000 * 1.27,
    by_type: Object.fromEntries([...new Set(out.map(s => s.type))].map(t => [t, out.filter(s => s.type === t).reduce((a, s) => a + s.monthly_equiv, 0)])), price_changes: [{ merchant: "EXAMPLE STREAMING", from: 499, to: 649 }] } };
}
function accounts(includeClosed = false): Accounts {
  const d = db();
  const isClosed = (a: Account) => a.stale && Math.abs(a.balance) < 1;
  const cards: Account[] = d.cardRows.map(({ outstanding: _o, due_date_estimated: _e, days_to_due: _d, overdue_risk: _r, limit: _l, utilisation: _u, ...a }) => a);
  const all = [...d.banks, ...cards];
  return { accounts: includeClosed ? all : all.filter(a => !isClosed(a)), hidden_closed: includeClosed ? 0 : all.filter(isClosed).length, totals: { cash: d.cash, card_outstanding: d.cardOut, cash_stale: d.banks.filter(b => b.stale).reduce((a, b) => a + b.balance, 0), stale_accounts: d.banks.filter(b => b.stale).length } };
}
function liabilities(): Liabilities {
  const d = db();
  return { cards: d.cardRows, hidden_closed: 0, totals: { card_outstanding: d.cardOut, card_billed: d.cardRows.reduce((a, c) => a + (c.billed || 0), 0), card_unbilled: d.cardRows.reduce((a, c) => a + (c.unbilled || 0), 0), monthly_emi: 18450, stale_cards: 0,
    utilisation: d.cardOut / d.cardRows.reduce((a, c) => a + (c.limit || 0), 0) },
    loans: [{ key: "debit:m900:bank:example:1234:monthly", name: "Car loan EMI (Example Bank)", emi: 18450, period: "monthly", next: localIso(addDays(TODAY, 9)), status: "active", since: localIso(addDays(TODAY, -400)), payments: 13, account: acctRef(BANK) }] };
}

// ------------------------------------------------------------------ net worth moves since yesterday
function moves(): Moves {
  const d = db();
  const priced = d.hold.filter(h => !h.p.ins.unitless && h.px != null).slice(0, 8);
  const rows: MoveRow[] = priced.map((h, i) => {
    const r = ((i * 37) % 7 - 3) / 100;                        // a deterministic -3%..+3% day
    const pNow = h.px!, pThen = pNow / (1 + r);
    const back = i === 2 ? Math.round(h.units / 4) : 0;        // one statement import that adds an old purchase
    const bought = i === 0 ? +(5000 / pNow).toFixed(3) : 0;    // a ₹5,000 SIP allotted today
    const uThen = h.units - back - bought;
    const row = { instrument: { key: h.p.ins.key, label: h.p.ins.label }, class: h.p.ins.cls, platform: h.p.ins.platform.label,
      units_then: uThen, units_now: h.units, price_then: pThen, price_now: pNow, value_then: uThen * pThen, value_now: h.units * pNow,
      market: uThen * (pNow - pThen), new_trades: bought * pNow, back_dated: back * pNow, change: 0, at_cost: false };
    return { ...row, change: row.market + row.new_trades + row.back_dated };
  });
  const cls0 = priced[0]?.p.ins.cls ?? "Mutual Funds";
  const pending: MoveRow = { instrument: { key: "Mutual Funds:Fund purchase awaiting units", label: "Fund purchase awaiting units" }, class: cls0, platform: priced[0]?.p.ins.platform.label ?? null,
    units_then: 0, units_now: 3000, price_then: null, price_now: null, value_then: 0, value_now: 3000, market: 0, new_trades: 3000, back_dated: 0, change: 3000, at_cost: true };
  rows.push(pending);
  rows.sort((a, b) => Math.abs(b.change) - Math.abs(a.change));
  const classes = [...new Set(rows.map(r => r.class!))].map(c => {
    const rs = rows.filter(r => r.class === c);
    const s = (f: "market" | "new_trades" | "back_dated" | "change") => rs.reduce((a, r) => a + r[f], 0);
    const now = d.hold.filter(h => h.p.ins.cls === c).reduce((a, h) => a + h.value, 0);
    return { class: c, value_then: now - s("change"), value_now: now, change: s("change"), market: s("market"), new_trades: s("new_trades"), back_dated: s("back_dated"), interest: 0, unexplained: 0 };
  });
  classes.push({ class: "EPF", value_then: 400000, value_now: 400312, change: 312, market: 0, new_trades: 0, back_dated: 0, interest: 312, unexplained: 0 });
  const sum = (f: "market" | "back_dated" | "new_trades") => rows.reduce((a, r) => a + r[f], 0);
  const moved = sum("new_trades"), cashChange = -moved - 1840;  // the purchases came out of the bank, plus a day's spending
  const buckets = { market: sum("market"), interest: 312, spending_income: cashChange + moved, back_dated: sum("back_dated"), unexplained: 0 };
  const change = Object.values(buckets).reduce((a, b) => a + b, 0);
  const bought = rows.filter(r => Math.abs(r.new_trades) >= 0.5);
  const byMarket = rows.filter(r => r.market).sort((a, b) => b.market - a.market);
  return { available: true, base_date: localIso(addDays(TODAY, -1)), base_net_worth: d.investments + d.cash - d.cardOut - change, net_worth: d.investments + d.cash - d.cardOut,
    change, buckets, transfer: { amount: moved, cash_change: cashChange, count: bought.length, at_cost: 3000, classes: [...new Set(bought.map(r => r.class!))], rows: bought },
    classes, rows, gainers: byMarket.filter(r => r.market > 0).slice(0, 5), losers: byMarket.filter(r => r.market < 0).reverse().slice(0, 5), note: null };
}

// ------------------------------------------------------------------ investments year by year
function yearly(basis: "calendar" | "fy" = "calendar"): Yearly {
  const pts = history().points;
  if (!pts.length) return { basis, rows: [], note: "" };
  const at = (iso: string) => { let p: HistoryPoint | null = null; for (const x of pts) { if (x.date <= iso) p = x; else break; } return p; };
  const first = pts[0].date, last = pts[pts.length - 1].date;
  const fy = basis === "fy";
  let y = Number(first.slice(0, 4)) - (fy && Number(first.slice(5, 7)) < 4 ? 1 : 0);
  const rows: YearRow[] = [];
  for (; ; y++) {
    const start = fy ? `${y}-04-01` : `${y}-01-01`, end = fy ? `${y + 1}-03-31` : `${y}-12-31`;
    if (start > last) break;
    const prev = localIso(addDays(new Date(Number(start.slice(0, 4)), Number(start.slice(5, 7)) - 1, Number(start.slice(8))), -1));
    const a = at(prev), b = at(end < last ? end : last)!;
    const v0 = a?.value ?? 0, c0 = a?.invested ?? 0, added = b.invested - c0, growth = b.value - v0 - added, base = v0 + added / 2;
    rows.push({ label: fy ? `FY ${y}-${String(y + 1).slice(2)}` : String(y), start: start < first ? first : start, end: b.date, partial: end > last,
      start_value: v0, money_added: added, growth, growth_pct: base > 0 ? growth / base : null, end_value: b.value, classes: b.classes });
  }
  return { basis, rows, note: "Investments only (cash is not recorded for past years). Growth = end value − start value − money added; growth % = growth ÷ (start value + half the money added)." };
}

// ------------------------------------------------------------------ overview, meta, system
function overview(period = "12m"): Overview {
  const d = db();
  const per = resolvePeriod(period);
  const series = cashflow({ period: "13m" }).series;
  const cur = series[series.length - 1];
  const full = series.slice(0, -1).filter(s => s.status === "complete").slice(-12);
  const lastFull = full[full.length - 1];
  const inc12 = full.reduce((a, s) => a + s.income, 0), sp12 = full.reduce((a, s) => a + s.spend, 0);
  const burn = full.slice(-6).reduce((a, s) => a + s.spend, 0) / Math.max(1, full.slice(-6).length);
  const days = TODAY.getDate(), dim = daysIn(CUR);
  const inv = perf(d.hold);
  const metric = (id: string, label: string, value: number | null, unit: Metric["unit"], formula: string, inputs: Record<string, unknown>, window: string | null = null, status: Metric["status"] = null): Metric => ({ id, label, value, unit, formula, inputs, window, status });
  const win = full.length ? `${full[0].month} to ${full[full.length - 1].month}` : null;
  const liquid = d.cash;
  const metrics: Metric[] = [
    metric("net_worth", "Net worth", d.investments + d.cash - d.cardOut, "inr", "investments + cash - card outstanding", { investments: d.investments, cash: d.cash, card_outstanding: d.cardOut }),
    metric("savings_rate_month", "Savings rate (last complete month)", lastFull?.savings_rate ?? null, "ratio", "(income - net spend) / income", { income: lastFull?.income ?? 0, spend: lastFull?.spend ?? 0 }, lastFull?.month ?? null),
    metric("savings_rate_12m", "Savings rate (12 complete months)", inc12 ? (inc12 - sp12) / inc12 : null, "ratio", "sum(income - net spend) / sum(income)", { income: inc12, spend: sp12 }, win),
    metric("burn", "Monthly burn", burn, "inr", "mean net spend of the last 6 complete months", { months: 6 }, win),
    metric("essential_burn", "Essential monthly spend", full.slice(-6).reduce((a, s) => a + s.essential_spend, 0) / Math.max(1, full.slice(-6).length), "inr", "mean essential spend of the last 6 complete months", {}, win),
    metric("liquid_assets", "Liquid money", liquid, "inr", "bank balances + liquid funds", { cash: d.cash }),
    metric("runway_months", "Runway", burn ? liquid / burn : null, "months", "liquid assets / burn", { liquid, burn }),
    metric("emergency_cover", "Emergency fund cover", burn ? liquid / burn : null, "months", "liquid assets / essential burn, against the 6-month target", { target_months: 6 }, null, burn && liquid / burn >= 6 ? "good" : "warning"),
    metric("investable_surplus", "Investable surplus", (inc12 - sp12) / Math.max(1, full.length), "inr", "mean monthly savings, 12 complete months", {}, win),
    metric("invested_share_12m", "Share of savings invested", inc12 ? full.reduce((a, s) => a + s.net_invested, 0) / inc12 : null, "ratio", "net invested / income, 12 complete months", {}, win),
    metric("committed_monthly", "Committed monthly outflow", 41000 + 18450, "inr", "rent + EMIs + subscriptions + bills (recurring streams)", {}),
    metric("card_outstanding", "Card outstanding", d.cardOut, "inr", "billed + unbilled across cards", {}),
    metric("categorised_share", "Spend with a real category", 0.93, "ratio", "categorised spend / spend", {}, per.label),
    metric("xirr", "Portfolio XIRR", inv.xirr, "ratio", "XIRR of every investment flow + current value", {}),
  ];
  const attention: Attention[] = [
    { level: "warning", kind: "card_due", text: `${CARD.label}: bill due ${localIso(addDays(TODAY, 4))}`, amount: 34218.4, link: { page: "accounts", account: CARD.key } },
    { level: "warning", kind: "unusual", text: "ELECTRONICS MEGASTORE ₹48,999 is over 3× the usual Shopping spend", amount: 48999, link: { page: "activity", merchant: merchRef("ELECTRONICS MEGASTORE").key } },
    { level: "info", kind: "stale_balance", text: `${OLD.label} has not updated in over a year`, amount: OLD.balance, link: { page: "accounts", account: OLD.key } },
    { level: "warning", kind: "allocation", text: "Mutual Funds is 9% below target", amount: 180000, link: { page: "investments", class: "Mutual Funds" } },
    { level: "info", kind: "data_gap", text: `${monthAdd(CUR, -7)}: no data from ${BANK2.label}`, link: { page: "cashflow", month: monthAdd(CUR, -7) } },
    { level: "info", kind: "stale_price", text: "DEMOCONSUMER price is 9 days old", link: { page: "investments", instrument: "INE000EX0003" } },
    { level: "info", kind: "categorise", text: "7% of spend has no category; one merchant covers most of it", link: { page: "activity", category: "none" } },
  ];
  const top5 = [...d.hold].sort((a, b) => b.value - a.value).slice(0, 5).reduce((a, h) => a + h.value, 0) / d.investments;
  const assets = d.investments + d.cash;
  const byClass = new Map<string, number>();
  for (const h of d.hold) byClass.set(h.p.ins.cls, (byClass.get(h.p.ins.cls) || 0) + h.value);
  byClass.set("Cash", d.cash);
  const target: Record<string, number> = { "Mutual Funds": 0.45, Stocks: 0.15, "US Stocks": 0.1, Crypto: 0.03, Gold: 0.07, PPF: 0.05, EPF: 0.08, Cash: 0.05 };
  const catNow = tree("spending", { period: "this_month", levels: "category" }).tree.children || [];
  return {
    asof: localTs(NOW), period: stripPeriod(per),
    net_worth: { value: d.investments + d.cash - d.cardOut, investments: d.investments, cash: d.cash, card_outstanding: d.cardOut, invested: d.invested, gain: d.investments - d.invested, xirr: inv.xirr,
      day_change: inv.day_change, investments_30d_ago: d.investments * 0.985, investments_change_30d: d.investments * 0.015, contributions_30d: 96000 },
    metrics,
    this_month: { month: CUR, spend: cur.spend, income: cur.income, invested: cur.invested, projected_spend: days >= 5 ? cur.spend / days * dim : cur.spend, avg_spend: burn, avg_basis: full.length ? `your usual: average of the last ${Math.min(3, full.length)} complete months` : null, days_elapsed: days, days_in_month: dim },
    series,
    allocation: [...byClass].map(([c, v]) => ({ class: c, value: v, pct: v / assets, target: target[c] ?? null, drift: target[c] != null ? v / assets - target[c] : null })),
    movers: catNow.filter(c => !c.others).slice(0, 3).map(c => ({ category: ref(c.key, c.label), this_month: c.value, avg_to_date: (c.compare?.prev?.value ?? 0), delta: c.compare?.prev?.delta ?? 0, filters: { category: c.key, month: CUR } })),
    upcoming: recurring().upcoming,
    attention,
    insights: [{ level: "info", text: `Top 5 holdings are ${Math.round(top5 * 100)}% of the portfolio.` }, { level: "tip", text: "₹1,02,350 of this year's LTCG exemption is unused; harvesting before 31 Mar books gains tax-free." }],
  };
}
function meta(): Meta {
  const d = db();
  return {
    today: d.today,
    taxonomy: { spend: GROUPS.filter(g => g.kind === "spend").map(g => ({ group: g.group, categories: g.categories, essential: g.essential })),
      income: GROUPS.filter(g => g.kind === "income").map(g => ({ group: g.group, categories: g.categories, essential: null })), other_kinds: [], fallback: {} },
    rails: Object.keys(RAILS).map(railRef), kinds: ["spend", "income", "refund", "received_back", "family_in", "investment", "redemption", "card_payment", "transfer"],
    accounts: ACCTS.map(a => { const rs = d.ledger.filter(t => t.account.key === a.key); return { key: a.key, label: a.label, account_type: a.type, owner: "self", first: rs.at(-1)?.ts.slice(0, 10) || d.today, last: rs[0]?.ts.slice(0, 10) || d.today, rows: rs.length }; }),
    months: d.months, asset_classes: [...new Set(INSTRUMENTS.map(i => i.cls)), "Cash"], platforms: [...new Map(INSTRUMENTS.map(i => [i.platform.key, i.platform.label]))].map(([k, l]) => [k, l]),
    periods: ["this_month", "last_month", "3m", "6m", "12m", "24m", "ytd", "fy", "last_fy", "all"],
    settings: { monthly_budget: BUDGET, target_allocation: { "Mutual Funds": 0.45, Stocks: 0.15, "US Stocks": 0.1, Crypto: 0.03, Gold: 0.07, PPF: 0.05, EPF: 0.08, Cash: 0.05 }, emergency_fund_months: 6, rebalance_band: 0.05 },
  };
}
function feed(minAgo: number, expectedSeconds: number): Feed {
  const age = minAgo * 60;
  return { at: ago(minAgo), age_seconds: age, expected_seconds: expectedSeconds, lag: age / expectedSeconds, late: age > expectedSeconds * 2 };
}
function version(): Version {
  const feeds = { mail: feed(4, 900), sms: feed(1, 300), prices: feed(95, 86400) };
  const oldest = Object.entries(feeds).sort((a, b) => (b[1].lag ?? Infinity) - (a[1].lag ?? Infinity))[0];
  return { ledger_version: VERSION, feeds, oldest_feed: oldest[0], oldest_feed_at: oldest[1].at, generated: localTs(NOW) };
}
function system(): System {
  const d = db();
  const job = (j: string, min: number, ok = 1, detail: string | null = null) => ({ job: j, last_run: ago(min), last_ok: ok, runs: 288, failures_24h: ok ? 0 : 1, detail });
  return {
    jobs: [job("live", 3), job("mail", 3), job("sms", 1), job("organize", 4), job("inbox", 3), job("resolve", 1), job("snapshot", 300), job("history", 600, 0, "requests.exceptions.ReadTimeout: price feed timed out after 20s (synthetic example)"), job("nightly", 900)],
    unparsed: [
      { received: ago(180), sender: "alerts@example-bank.test", subject: "Your account statement is ready", snippet: "Dear Customer, your e-statement for xx1234 ..." },
      { received: ago(1500), sender: "SMS · EX-BANK", subject: "Rs 1,250 debited via new channel", snippet: "Rs 1,250 debited from A/c xx1234 via NEWPAY ref 000000000001" },
    ],
    unparsed_formats: [
      { channel: "email", sender: "@example-bank.test", subject: "Your account statement is ready", reason: "no parser matched", sample: "Dear <name>,\nyour e-statement for XX9999 for the period 99-99-9999 to 99-99-9999 is attached.", count: 1, first: ago(180), last: ago(180) },
      { channel: "sms", sender: "EX-BANK", subject: "", reason: "no parser matched", sample: "Rs 9,999 debited from A/c XX9999 via NEWPAY to <name> ref 999999999999", count: 1, first: ago(1500), last: ago(1500) },
    ],
    unparsed_count: 2, unparsed_recent: 2,
    coverage: [
      { channel: "email", sender: "alerts@example-bank.test", messages: 812, produced: 790, not_understood: 1 },
      { channel: "sms", sender: "EX-BANK", messages: 1460, produced: 1441, not_understood: 1 },
      { channel: "email", sender: "statements@example-cc.test", messages: 48, produced: 48, not_understood: 0 },
    ],
    documents: [
      { kind: "cas_mf", docs: 3, date_from: `${START}-01`, date_to: localIso(addDays(TODAY, -12)), rows: d.trades.filter(t => t.origin === "cas").length },
      { kind: "tradebook", docs: 2, date_from: `${monthAdd(START, 3)}-01`, date_to: localIso(addDays(TODAY, -30)), rows: d.trades.filter(t => t.origin === "tradebook").length },
    ],
    link_coverage: [{ kind: "card_settlement (card side)", eligible: 48, linked: 47 }, { kind: "own_transfer", eligible: 40, linked: 40 }, { kind: "funded investment", eligible: 42, linked: 38 }],
    kind_violations: [],
    reconciliation: d.hold.filter(h => ["Mutual Funds", "Stocks", "Gold"].includes(h.p.ins.cls)).map((h, i) => ({ instrument: h.p.ins.label, instrument_key: h.p.ins.key, platform: null, scope: h.p.ins.cls === "Mutual Funds" ? "registrar" : "depository",
      as_of: localIso(addDays(TODAY, -12)), source_units: h.units, ledger_units: i === 3 ? h.units * 0.97 : h.units, ok: i !== 3 })),
    verify: { passed: 71, failed: 1, checks: [
      { name: "mf_units_vs_cas", description: "ledger vs registrar statement", kind: "consistency", pass: true, passed: 6, failed: 0, skipped: 0, failures: [] },
      { name: "demat_vs_depository", description: "ledger vs depository statement", kind: "consistency", pass: false, passed: 7, failed: 1, skipped: 0, failures: [{ label: "ACMEBANK", as_of: localIso(addDays(TODAY, -12)), reason: "ledger 3% below statement" }] },
      { name: "bank_statement_rollforward", description: "statement lines vs closing balances", kind: "consistency", pass: true, passed: 48, failed: 0, skipped: 0, failures: [] },
      { name: "card_cycle_identity", description: "next due = due + spend - credits", kind: "independent", pass: true, passed: 10, failed: 0, skipped: 0, failures: [] },
    ] },
    months: d.months, feeds: version().feeds, latest_price_date: d.today, sms_cursor_reset: null,
    ledger: { first: d.ledger.at(-1)?.ts, last: d.ledger[0]?.ts, rows: d.ledger.length, version: VERSION },
    generated: localTs(NOW),
  };
}

// ------------------------------------------------------------------ review and rules (REVIEW-2 N6)
function review(period = "12m", top = 20): Review {
  const per = resolvePeriod(period);
  const rows = db().ledger.filter(t => per.monthsList.includes(t._month) && t.kind === "spend");
  const spend = rows.reduce((a, t) => a + t.amount, 0);
  const unc = rows.filter(t => t.category.key === "none");
  const unclassified = unc.reduce((a, t) => a + t.amount, 0);
  const byM = new Map<string, Row[]>();
  for (const t of unc) byM.set(t.merchant.key!, [...(byM.get(t.merchant.key!) || []), t]);
  let cum = 0;
  const out = [...byM].map(([k, ts]) => ({ k, ts, amount: ts.reduce((a, t) => a + t.amount, 0) })).sort((a, b) => b.amount - a.amount).slice(0, top).map(({ k, ts, amount }) => {
    cum += amount;
    const m = ts[0].merchant;
    return { merchant: m, category: ref("none", "Uncategorised"), amount, count: ts.length, months: new Set(ts.map(t => t._month)).size, rails: [...new Set(ts.map(t => t.rail.key!))],
      last: ts[0].ts.slice(0, 10), share_of_spend: spend ? amount / spend : null, cumulative_share_of_unclassified: unclassified ? cum / unclassified : null,
      suggested_rule: { pattern: `^${(m.label || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`, category: "<choose a category>" }, filters: { category: "none", merchant: k, kind: "spend" } };
  });
  return { period: stripPeriod(per), spend, unclassified, categorised_share: spend ? 1 - unclassified / spend : null, merchants: byM.size, rows: out,
    how_to_fix: "Add a rule to config.json category_rules for each merchant (or press Make this a rule), then resolve runs again." };
}
function addRule(rule: CategoryRule) {
  const cat = Object.keys(CAT_ID).find(c => c.toLowerCase() === rule.category.trim().toLowerCase());
  if (!cat) throw new ApiError(`Unknown category "${rule.category}". Pick one from the list.`, 400);
  if (rule.pattern != null && (rule.pattern.length < 3 || /^\.?\*?$/.test(rule.pattern))) throw new ApiError("That pattern would match almost everything; make it more specific.", 400);
  let re: RegExp | null = null;
  if (rule.pattern) { try { re = new RegExp(rule.pattern, "i"); } catch { throw new ApiError("That pattern is not a valid regular expression.", 400); } }
  const hits = db().ledger.filter(t => t.kind === "spend" && (rule.merchant_id != null ? t.merchant.key === String(rule.merchant_id) : re!.test(t.merchant.label || "")));
  setTimeout(() => {      // resolve runs in the background, then the ledger version changes
    for (const t of hits) { t.category = catRef(cat); t.group = groupRef(cat); }
    VERSION = `mock-${Date.now().toString(36)}`;
  }, 1500);
  const result: RuleResult = { ok: true, rule: { kind: "spend", category: cat, pattern: rule.pattern ?? `^${(hits[0]?.merchant.label || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$` },
    group: CAT_GROUP[cat].group, new_category: false, sample_matches: hits.length, resolved: false, resolve_requested_at: localTs(new Date()), ledger_version: VERSION, poll: "/api/version" };
  return result;
}

// ------------------------------------------------------------------ the FIRE goal
function fire(): FireGoal {
  const d = db();
  const monthly = 500000, swr = 0.035, inflation = 0.06, realReturn = 0.05;
  const targetToday = monthly * 12 / swr;
  const locked = new Set(["PPF", "EPF", "NPS"]);
  const byClass = new Map<string, number>();
  for (const h of d.hold) byClass.set(h.p.ins.cls, (byClass.get(h.p.ins.cls) || 0) + h.value);
  const included = [...byClass].map(([c, v]) => ({ key: c, label: c, value: v, locked: locked.has(c), reason: locked.has(c) ? "counted, but locked until retirement age" : null }));
  included.push({ key: "Cash", label: "Cash in bank", value: d.cash, locked: false, reason: null });
  const excluded = [{ key: "home", label: "Primary residence", value: 0, reason: "a home you live in pays no income (analytics.goals.fire.exclude)" }, { key: "Unlisted", label: "Unlisted shares", value: 0, reason: "illiquid (analytics.goals.fire.exclude)" }];
  const investable = included.reduce((a, x) => a + x.value, 0) - d.cardOut;
  const since = localIso(addDays(TODAY, -365));
  const net12 = d.trades.filter(t => t.date > since).reduce((a, t) => a + (t.type === "Sell" ? -t.amount : t.amount), 0);
  const monthlyInvest = net12 / 12;
  const rm = Math.pow(1 + realReturn, 1 / 12) - 1;
  let corpus = investable, months = 0;
  const projection: FireGoal["projection"] = [];
  const y0 = TODAY.getFullYear();
  let fiMonths: number | null = null;
  for (months = 0; months <= 12 * 45; months++) {
    if (months % 12 === 0) {
      const yrs = months / 12, f = Math.pow(1 + inflation, yrs);
      projection.push({ year: y0 + yrs, corpus_today: corpus, corpus_nominal: corpus * f, target_today: targetToday, target_nominal: targetToday * f });
    }
    if (fiMonths == null && corpus >= targetToday) fiMonths = months;
    if (fiMonths != null && months >= fiMonths + 36 && months % 12 === 0) break;
    corpus = corpus * (1 + rm) + monthlyInvest;
  }
  const years = fiMonths == null ? null : fiMonths / 12;
  const fiDate = fiMonths == null ? null : localIso(new Date(TODAY.getFullYear(), TODAY.getMonth() + fiMonths, 1));
  const targetYear = y0 + 15, n = (targetYear - y0) * 12, g = Math.pow(1 + rm, n);
  const required = Math.max(0, (targetToday - investable * g) * rm / (g - 1));
  const A = (key: string, label: string, value: unknown, unit: string, source: "config" | "default", explanation: string) =>
    ({ key, label, value, unit, source, config_path: `analytics.goals.fire.${key}`, explanation });
  return {
    configured: true, monthly_passive_income: monthly, swr, inflation, real_return: realReturn,
    target_corpus_today: targetToday, target_corpus_future: years == null ? null : targetToday * Math.pow(1 + inflation, years),
    investable_now: investable, breakdown: { included, excluded }, progress: investable / targetToday,
    trailing_12m_net_investing: monthlyInvest, window: { from: since.slice(0, 7), to: monthAdd(CUR, -1), months: 12 },
    formulas: { target_corpus_today: "12 x monthly_passive_income / swr", progress: "investable_now / target_corpus_today",
      years_to_fi: "months until investable_now grows (real_return, monthly) plus trailing_12m_net_investing each month reaches the target" },
    years_to_fi: years, fi_date: fiDate, target_age: null, target_year: targetYear, required_monthly_investment: required, projection,
    // keys and units as analytics/goals.py emits them (REVIEW-2 N11: the mock follows the contract's meaning)
    assumptions: [
      A("monthly_passive_income", "Monthly passive income (today's rupees)", monthly, "inr", "config", "The income the corpus must pay every month, in today's money."),
      A("swr", "Safe withdrawal rate", swr, "ratio", "default", "Share of the corpus withdrawn per year; 3.5% is conservative for a long Indian retirement, 4% is the common US rule."),
      A("inflation", "Inflation", inflation, "ratio", "default", "Used to show future rupees. The plan itself is in today's money, so it does not move the date."),
      A("real_return", "Expected real return", realReturn, "ratio", "default", "Portfolio return above inflation. A balanced equity/debt mix has historically earned 4-6% real in India."),
      A("include_locked", "Count locked retirement savings", true, "bool", "default", "EPF, PPF and NPS count towards the corpus but are flagged as locked until retirement age."),
      A("exclude_classes", "Not counted", ["Real Estate", "Primary Residence", "Unlisted"], "list", "default", "Asset classes that cannot fund spending."),
      A("target_year", "Target year", targetYear, "year", "default", "Optional. Sets the monthly investment needed to reach the goal by then."),
      A("target_age", "Target age", null, "years", "default", "Optional, with birth_year: the age you want to stop working."),
      A("birth_year", "Birth year", null, "year", "default", "Optional, used with target_age."),
    ],
  };
}

// ------------------------------------------------------------------ first-run setup (wizard)
// Holds only presence flags and public settings; secrets passed to it are checked for shape and discarded.
const SETUP: SetupState = {
  first_run: false,
  demo: false,
  steps: [],
  gmail: { connected: false, addresses: [], last_error: null },
  identity: { pan: false, name: false, dob: false, pran: false },
  sms: { forwarding_seen: false, full_disk_access: false, python_path: "/Users/jane/finboard/.venv/bin/python3.12", last_checked: "" },
  profile: { self_names: [], employer: null, family_accounts: [], fire_monthly_income: null },
  statements: [
    { key: "cas_mf", label: "Mutual fund statement (CAS)", why: "Every mutual fund you hold, whichever app you bought it on, with exact units.", link: "https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement",
      fields: [{ label: "Statement type", value: "Detailed (includes transaction listing)" }, { label: "Period", value: "Specific: 01-01-1990 to today" }, { label: "Folio listing", value: "Transacted and non-transacted" }, { label: "Email", value: "the Gmail you connected" }, { label: "Password", value: "your PAN, in capitals" }], requested: false, received: false },
    { key: "depository", label: "Depository statement (NSDL / CDSL)", why: "Stocks, ETFs, bonds and gold bonds across all your demat accounts.", link: "https://www.cdslindia.com/CAS/LoginCAS.aspx",
      fields: [{ label: "Frequency", value: "Monthly, by email" }, { label: "Email", value: "the address your broker has on file" }], requested: false, received: false },
    { key: "bank_statement", label: "Bank e-statements", why: "Your bank balance to the paisa, including transactions that never sent an alert.", link: "",
      fields: [{ label: "Where", value: "Net banking → e-statements / statement subscription" }, { label: "Frequency", value: "Monthly, by email" }], requested: false, received: false },
  ],
  sync: { state: "idle", phase: null, progress: 0, messages: 0, transactions: 0, started_at: null, error: null },
};
let syncStarted = 0;
// demo: ?firstrun=1 starts the mock as a brand-new install, so the wizard opens instead of the dashboard
try { if (new URLSearchParams(location.search).get("firstrun") === "1") SETUP.first_run = true; } catch { /* no location (tests) */ }
function setupState(): SetupState {
  if (SETUP.sync.state === "running") {
    const t = (Date.now() - syncStarted) / 12000;
    const phases = ["Reading past mail", "Reading SMS", "Opening statements", "Building your ledger", "Valuing investments"];
    SETUP.sync = { ...SETUP.sync, progress: Math.min(1, t), phase: phases[Math.min(phases.length - 1, Math.floor(t * phases.length))], messages: Math.round(Math.min(1, t) * 2480), transactions: Math.round(Math.min(1, t) * 1630) };
    if (t >= 1) { SETUP.sync = { ...SETUP.sync, state: "done", phase: "Done", progress: 1 }; SETUP.first_run = false; }
  }
  const st = SETUP;
  st.steps = [
    { key: "welcome", done: true, optional: false },
    { key: "gmail", done: st.gmail.connected, optional: false },
    { key: "identity", done: st.identity.pan && st.identity.name && st.identity.dob, optional: false },
    { key: "sms", done: st.sms.full_disk_access, optional: true },
    { key: "profile", done: st.profile.self_names.length > 0, optional: true },
    { key: "statements", done: st.statements.every(x => x.requested || x.received), optional: true },
    { key: "sync", done: st.sync.state === "done", optional: false },
  ];
  return JSON.parse(JSON.stringify(st));
}
const ok = () => ({ ok: true });
function setupGmail(address: string, appPassword: string) {
  if (!/^[^@\s]+@(gmail|googlemail)\.com$/i.test(address.trim())) throw new ApiError("That doesn’t look like a Gmail address.", 400);
  const pw = appPassword.replace(/\s+/g, "");
  if (!/^[a-z]{16}$/i.test(pw)) { SETUP.gmail.last_error = "Google rejected the login"; throw new ApiError("Google didn’t accept that app password. It is 16 letters; copy it again from the App passwords page.", 400); }
  SETUP.gmail = { connected: true, addresses: [...new Set([...SETUP.gmail.addresses, address.trim().toLowerCase()])], last_error: null };
  return { ok: true, address: address.trim().toLowerCase(), error: null };
}
function setupIdentity(v: IdentityInput) {
  const stored: string[] = [];
  if (v.pan != null) { if (!/^[A-Z]{5}[0-9]{4}[A-Z]$/.test(v.pan.trim().toUpperCase())) throw new ApiError("A PAN is 5 letters, then 4 digits, then 1 letter.", 400); SETUP.identity.pan = true; stored.push("pan"); }
  if (v.name != null) { if (v.name.trim().length < 2) throw new ApiError("Enter your name as it is printed on statements.", 400); SETUP.identity.name = true; stored.push("name"); }
  if (v.dob != null) { if (!/^\d{4}-\d{2}-\d{2}$/.test(v.dob)) throw new ApiError("Enter your date of birth.", 400); SETUP.identity.dob = true; stored.push("dob"); }
  if (v.pran) { if (!/^\d{12}$/.test(v.pran.trim())) throw new ApiError("A PRAN is 12 digits.", 400); SETUP.identity.pran = true; stored.push("pran"); }
  return { ok: true, stored, error: null };
}
function setupSmsCheck() {
  // the demo grants access on the second check, to show the live re-check
  SETUP.sms = { ...SETUP.sms, full_disk_access: !!SETUP.sms.last_checked, forwarding_seen: !!SETUP.sms.last_checked, last_checked: localTs(new Date()) };
  return { ...SETUP.sms };
}
function setupProfile(v: ProfileInput) {
  SETUP.profile = { self_names: v.self_names ?? SETUP.profile.self_names, employer: v.employer ?? SETUP.profile.employer,
    family_accounts: v.family_accounts ?? SETUP.profile.family_accounts, fire_monthly_income: v.fire_monthly_income ?? SETUP.profile.fire_monthly_income };
  return ok();
}
function setupStatement(key: string, requested: boolean) {
  const st = SETUP.statements.find(x => x.key === key);
  if (!st) throw new ApiError("Unknown statement.", 400);
  st.requested = requested;
  if (requested && key === "cas_mf") setTimeout(() => { st.received = true; }, 4000);   // the demo "receives" the CAS shortly after
  return ok();
}
function setupSync() {
  if (!SETUP.gmail.connected) throw new ApiError("Connect Gmail first.", 400);
  syncStarted = Date.now();
  SETUP.sync = { state: "running", phase: "Starting", progress: 0, messages: 0, transactions: 0, started_at: localTs(new Date()), error: null };
  return ok();
}

// ------------------------------------------------------------------ the source
export const mockSource: DataSource = {
  kind: "mock",
  version: () => wait(version(), 10),
  meta: () => wait(meta()),
  system: () => wait(system()),
  overview: period => wait(overview(period)),
  networth: (_s, closed) => wait(networth(closed)),
  history: () => wait(history()),
  moves: () => wait(moves()),
  yearly: basis => wait(yearly(basis)),
  cashflow: o => wait(cashflow(o)),
  tree: (kind, o) => wait(tree(kind, o)),
  txns(filters: Filters, opts: TxnOpts = {}): Promise<TxnList> {
    const all = db().ledger;
    const f = Object.fromEntries(Object.entries(filters).filter(([, v]) => v)) as Filters;
    const sort = opts.sort || "ts", dir = opts.dir === "asc" ? 1 : -1;
    const key = (t: Row): string | number => sort === "amount" ? t.amount : sort === "ts" ? t.ts : (t[sort] as Ref).label || "";
    const rows = all.filter(t => matches(t, f)).sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0) * dir);
    const limit = Math.max(1, Math.min(opts.limit ?? 100, 1000)), offset = opts.offset ?? 0;
    const out: TxnList = { rows: rows.slice(offset, offset + limit).map(publicTxn), total: rows.length, limit, offset, filters: f as Record<string, string>,
      debit: rows.filter(t => t.direction === "debit").reduce((a, t) => a + t.amount, 0), credit: rows.filter(t => t.direction === "credit").reduce((a, t) => a + t.amount, 0), facets: null };
    if (opts.facets !== false) out.facets = Object.fromEntries(DIMS.map(d => [d, facet(all.filter(t => matches(t, f, d)), d)]));
    return wait(out);
  },
  txn(id: number): Promise<TxnDetail> {
    const t = db().ledger.find(x => x.id === id)!;
    return wait({ txn: publicTxn(t), sources: [
      { role: "primary", source_kind: t.origin === "bank_statement" ? "statement" : "alert", channel: t.origin === "sms" ? "sms" : "email", received: t.ts, sender: t.origin === "sms" ? "EX-BANK" : "alerts@example-bank.test", subject: t.origin === "sms" ? null : "Transaction alert", file_name: null },
      ...(t.origin !== "bank_statement" ? [{ role: "confirmed_by", source_kind: "statement", channel: "email", received: `${t._month}-28T09:00:00`, sender: "statements@example-bank.test", subject: "Monthly statement", file_name: "statement.pdf" }] : []),
    ] });
  },
  investments: (by, _s, closed) => wait(returns(by, closed)),
  holding: k => wait(holding(k)),
  allocation: () => wait(allocation()),
  tax: () => wait(tax()),
  sips: () => wait(sips()),
  benchmark: () => wait(benchmark()),
  recurring: () => wait(recurring()),
  accounts: (_s, closed) => wait(accounts(closed)),
  liabilities: () => wait(liabilities()),
  review: (period, top) => wait(review(period, top)),
  fire: () => wait(fire()),
  addRule: rule => { try { return wait(addRule(rule), 300); } catch (e) { return Promise.reject(e); } },
  setup: () => wait(setupState(), 60),
  setupGmail: (a, p) => { try { return wait(setupGmail(a, p), 900); } catch (e) { return Promise.reject(e); } },
  setupIdentity: v => { try { return wait(setupIdentity(v), 300); } catch (e) { return Promise.reject(e); } },
  setupSmsCheck: () => wait(setupSmsCheck(), 600),
  setupProfile: v => wait(setupProfile(v), 300),
  setupStatement: (k, r) => { try { return wait(setupStatement(k, r), 150); } catch (e) { return Promise.reject(e); } },
  setupSync: () => { try { return wait(setupSync(), 300); } catch (e) { return Promise.reject(e); } },
};

/** Every mock response, for scripts/validate-mock.mjs (checks them against the backend's pydantic models). */
export async function fixtures(): Promise<[string, unknown][]> {
  const s = mockSource;
  const first = (await s.txns({}, { limit: 1 })).rows[0];
  const inst = (await s.investments("instrument")).rows[0].key;
  return [
    ["Version", await s.version()], ["Meta", await s.meta()], ["System", await s.system()], ["Overview", await s.overview()],
    ["NetworthTree", await s.networth()], ["NetworthHistory", await s.history()], ["Moves", await s.moves()], ["Yearly", await s.yearly("calendar")], ["Yearly", await s.yearly("fy")],
    ["Cashflow", await s.cashflow({ period: "24m" })], ["Cashflow", await s.cashflow({ period: "12m", compare: "prev", filters: { category: catRef("Groceries").key! } })],
    ["Tree", await s.tree("spending", { period: "this_month" })], ["Tree", await s.tree("spending", { period: "12m", levels: "rail,merchant" })], ["Tree", await s.tree("income", { period: "3m" })],
    ["TxnList", await s.txns({ kind: "spend" }, { limit: 20 })], ["TxnDetail", await s.txn(first.id)],
    ["Returns", await s.investments("class")], ["Returns", await s.investments("platform")], ["Returns", await s.investments("instrument")],
    ["Holding", await s.holding(inst)], ["Allocation", await s.allocation()], ["Tax", await s.tax()], ["Benchmark", await s.benchmark()], ["Sips", await s.sips()], ["Recurring", await s.recurring()],
    ["Accounts", await s.accounts()], ["Liabilities", await s.liabilities()], ["Review", await s.review()], ["FireGoal", await s.fire()],
    ["Returns", await s.investments("platform", undefined, true)], ["Returns", await s.investments("instrument", undefined, true)], ["Accounts", await s.accounts(undefined, true)],
    ["NetworthTree", await s.networth(undefined, true)], ["SetupState", await s.setup()],
  ];
}
