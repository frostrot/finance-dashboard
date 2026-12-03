import { useLocation } from "wouter";
import type { Account } from "../api/types";
import { num, str } from "../api/types";
const short = (d: string) => new Date(d.slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });
import { full, paisa, when } from "../lib/format";
import { Table, type Col } from "./Table";

/** How a balance was derived, so it can be checked against the bank app. */
export function accountBasis(r: Account): string {
  if (r.account_type === "card") {
    const since = `${full(r.unbilled || 0)} spent since`;
    if (!r.statement_date) return `${full(r.unbilled || 0)} from alerts (no statement yet)`;
    const stmt = r.statement_due ?? r.billed ?? 0, left = r.billed ?? 0, paidOn = str(r, "paid_date");
    // a paid statement reads as paid, never as "₹0.00 billed"; only an unpaid balance is shown as due
    if (statementPaid(r) && left < 1) return `Statement ${full(stmt)} (${short(r.statement_date)}) paid${paidOn ? ` ${short(paidOn)}` : ""} · ${since}`;
    if (left >= 1) return `${full(left)} due${r.due_date ? ` ${short(r.due_date)}` : ""}${(r.paid || 0) >= 1 ? ` · ${full(r.paid)} paid so far` : ""} · ${since}`;
    return `No statement balance (${short(r.statement_date)}) · ${since}`;
  }
  const a = r.anchor;
  if (!a) return "from alerts only";
  const n = num(a, "txns_since") || 0, kind = str(a, "kind");
  return `${paisa(num(a, "balance"))} on ${(str(a, "ts") || "").slice(0, 10)} ${kind === "statement" ? "statement" : kind || "balance"}` + (n ? ` + ${n} alert${n > 1 ? "s" : ""} since` : "");
}
/** One rule everywhere: a statement is paid when nothing of it is left to pay (cycle status, or billed ≈ 0). */
export const statementPaid = (r: { cycle_status?: string | null; billed?: number | null; statement_due?: number | null }) =>
  /paid|settled/i.test(r.cycle_status || "") || ((r.billed ?? 0) < 1 && (r.statement_due ?? 0) >= 1);
export const accountValue = (r: Account) => (r.account_type === "card" ? (r.billed || 0) + (r.unbilled || 0) || r.balance : r.balance);
/** account pages are addressed by stable key, never by display name (RULINGS C27) */
export const accountHref = (key: string | null | undefined) => (key ? `/accounts/${encodeURIComponent(key)}` : "/accounts");
export const accountKey = (r: Account) => r.account_key || `id:${r.account_id}`;

type Row = (Account & { value: number; total?: false }) | { key: string; account: string; value: number; total: true };

/** Per-account balances with subtotals: cash in bank, then card dues. */
export function AccountsTable({ accounts, compact = false }: { accounts: Account[]; compact?: boolean }) {
  const [, navigate] = useLocation();
  const banks = accounts.filter(r => r.account_type !== "card"), cards = accounts.filter(r => r.account_type === "card");
  const row = (r: Account): Row => ({ ...r, value: accountValue(r), total: false });
  const total = (label: string, rs: Account[]): Row => ({ key: "total:" + label, account: label, total: true, value: rs.reduce((a, r) => a + (accountValue(r) || 0), 0) });
  const rows: Row[] = [...banks.map(row), ...(banks.length ? [total("Cash in bank", banks)] : []), ...cards.map(row), ...(cards.length ? [total("Card dues", cards)] : [])];
  const cols: Col<Row>[] = [
    { key: "account", label: "Account", render: r => r.total ? <b>{r.account}</b> : <span className="name">{r.account} <span className="pill" style={{ marginLeft: 4 }}>{r.account_type === "card" ? "Card" : "Bank"}</span>{r.owner && r.owner !== "self" ? <span className="pill" style={{ marginLeft: 4 }}>{r.owner}</span> : null}</span> },
    { key: "value", label: "Balance / due", num: true, render: r => r.total ? <b>{paisa(r.value)}</b> : paisa(r.value) },
    { key: "basis", label: "How it is computed", extra: compact, render: r => r.total ? "" : <span className="muted">{accountBasis(r)}</span> },
    { key: "as_of", label: "As of", render: r => r.total ? "" : <span className="muted">{when(r.as_of || r.ts)}{r.stale && <span className="pill warn" style={{ marginLeft: 6 }}>stale</span>}</span> },
  ];
  return (
    <Table cols={cols} rows={rows} showExtra={!compact} label="Accounts" empty="No accounts yet. Bank and card alerts or statements fill this in."
      rowClass={r => (r.total ? "tot" : "")} rowKey={r => (r.total ? r.key : accountKey(r))}
      canClick={r => !r.total} onRow={r => { if (!r.total) navigate(accountHref(r.account_key)); }} />
  );
}
