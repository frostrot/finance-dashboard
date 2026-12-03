import { Link, useLocation } from "wouter";
import { useTxns } from "../api/client";
import { useData, type Snapshot } from "../api/DataContext";
import type { Account, Card as CardRow, Liabilities } from "../api/types";
import { num } from "../api/types";
import { AccountsTable, accountBasis, accountHref, accountKey, accountValue, statementPaid } from "../components/AccountsTable";
import { BarList } from "../components/BarList";
import { ClosedToggle } from "../components/Closed";
import { useAccountsWithClosed } from "../api/client";
import { useState } from "react";
import { Table } from "../components/Table";
import { Card, Page, Pill, Section, Stat } from "../components/ui";
import { dateLong, full, inr, paisa, pct, when } from "../lib/format";
import { href } from "../lib/url";

export default function Accounts() {
  const [, navigate] = useLocation();
  const { data, household, setHousehold } = useData();
  const d = data as Snapshot;
  const lt = d.liabilities.totals;
  // closed accounts (₹0, nothing open) are left out by the API; include_closed shows them (totals are unaffected)
  const [showClosed, setShowClosed] = useState(false);
  const withClosed = useAccountsWithClosed(showClosed);
  const shown = showClosed && withClosed.data ? withClosed.data.accounts : d.accounts.accounts;
  const banks = shown.filter(a => a.account_type !== "card"), cards = shown.filter(a => a.account_type === "card");
  const cash = d.accounts.totals.cash ?? banks.reduce((a, b) => a + b.balance, 0), dues = num(lt, "card_outstanding") ?? cards.reduce((a, c) => a + accountValue(c), 0);
  const runway = d.overview.metrics.find(m => m.id === "runway_months"), burn = d.overview.metrics.find(m => m.id === "burn");
  const cur = d.overview.this_month?.month || d.meta.today.slice(0, 7);
  const spend = useTxns({ kind: "spend", month: cur }, { limit: 1 });
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Accounts" }]} eyebrow="Banks, cards and loans" title="Accounts"
      lede="Each balance says how it was computed and when it was last confirmed, so you can check it against the bank app. Click an account to see its ledger."
      actions={<label className="chip" style={{ cursor: "pointer" }} title="Include family members' accounts (include_family=1)"><input type="checkbox" checked={household} onChange={e => setHousehold(e.target.checked)} /> Household view</label>}>
      <div className="grid g-stats">
        <Stat label="Cash in bank" value={full(cash)} note={`${banks.length} account${banks.length === 1 ? "" : "s"}${d.accounts.totals.cash_stale ? ` · ${inr(d.accounts.totals.cash_stale)} in stale ones` : ""}`} />
        <Stat label="Card dues" value={full(dues)} note={`${inr(num(lt, "card_billed"))} billed + ${inr(num(lt, "card_unbilled"))} unbilled`} />
        <Stat label="Liquid net" value={full(cash - dues)} toneOf={cash - dues} note="cash minus card dues" />
        <Stat label="Cash runway" value={typeof runway?.value === "number" ? `${runway.value.toFixed(1)} mo` : "—"} note={typeof burn?.value === "number" ? `at ${inr(burn.value)}/mo spend` : "needs bank alerts"} />
      </div>
      <Section title="Bank accounts" note="Last statement closing balance plus alerts since. Stale accounts stay in totals, marked.">
        <div className="acct-grid">{banks.map(a => <AccountTile key={accountKey(a)} a={a} />)}{!banks.length && <Card><div className="empty">No bank accounts yet.</div></Card>}</div>
      </Section>
      <Section title="Cards & loans" id="cards" note="What you owe and when: card cycles with due dates and utilisation, and loan EMIs.">
        <div className="acct-grid" style={{ marginBottom: 20 }}>{cards.map(a => <AccountTile key={accountKey(a)} a={a} />)}{!cards.length && <Card><div className="empty">No cards yet.</div></Card>}</div>
        <Liability l={d.liabilities} />
      </Section>
      <Section title="All balances" note="Balance per bank account and amount due per card, with subtotals.">
        <Card><div className="table-wrap"><AccountsTable accounts={shown} /></div>
          <ClosedToggle hidden={d.accounts.hidden_closed} show={showClosed} toggle={() => setShowClosed(v => !v)} noun="closed accounts" /></Card>
      </Section>
      <Section title="Spend by card or account" note="This month. Click one to explore its spending.">
        <div className="grid g-2">
          <Card>
            <BarList items={(spend.data?.facets?.account || []).filter(a => a.debit > 0).map(a => ({ key: a.key, label: a.label ?? a.key, value: a.debit }))}
              onSelect={k => navigate(href("/cashflow", { account: k }))} empty={spend.loading ? "Loading…" : "No spending yet this month."} />
          </Card>
        </div>
      </Section>
    </Page>
  );
}

function Liability({ l }: { l: Liabilities }) {
  const cards = [...l.cards].sort((a, b) => (a.due_date || "9") < (b.due_date || "9") ? -1 : 1);
  return (
    <div className="grid g-21">
      <Card title="Dues calendar" note={`Statement amounts, due dates and how much of each limit is in use${num(l.totals, "utilisation") != null ? ` · overall ${pct(num(l.totals, "utilisation"), 0)}` : ""}`}>
        <div className="table-wrap"><Table<CardRow> rows={cards} label="Card dues" empty="No card statements yet." rowKey={r => accountKey(r)} cols={[
          { key: "account", label: "Card", render: r => <Link className="name" href={accountHref(r.account_key)}>{r.account}</Link> },
          { key: "due_date", label: "Due", render: r => r.due_date ? <span>{dateLong(r.due_date)}{r.due_date_estimated ? " (est.)" : ""} <DueBadge c={r} /></span> : <span className="faint">no statement</span> },
          { key: "statement_due", label: "Statement due", num: true, render: r => paisa(r.statement_due ?? r.billed ?? 0) },
          { key: "min_due", label: "Minimum", num: true, render: r => r.min_due == null ? "—" : full(r.min_due) },
          { key: "utilisation", label: "Utilisation", num: true, render: r => r.limit ? <Utilisation u={r.utilisation ?? r.outstanding / r.limit} /> : <span className="faint">limit unknown</span> },
        ]} /></div>
      </Card>
      <Card title="Loans" note={`EMIs detected from recurring debits${num(l.totals, "monthly_emi") ? ` · ${full(num(l.totals, "monthly_emi"))} a month` : ""}`}>
        {l.loans.length ? (
          <div className="attn">{l.loans.map(x => (
            <div key={x.key} className="attn-item" style={{ gridTemplateColumns: "minmax(0,1fr) auto" }}>
              <span className="attn-text"><b>{x.name}</b><small>{x.period} · {x.payments} paid since {when(x.since)}{x.next ? ` · next ${when(x.next)}` : ""} · from {x.account.label}</small></span>
              <span className="tnum" style={{ fontWeight: 600 }}>{full(x.emi)}</span>
            </div>
          ))}</div>
        ) : <div className="empty">No loans detected. EMI debits show up here once seen.</div>}
      </Card>
    </div>
  );
}

function DueBadge({ c }: { c: CardRow }) {
  if (statementPaid(c)) return <Pill kind="ok">paid{c.paid_from ? ` from ${c.paid_from}` : ""}</Pill>;
  const n = c.days_to_due;
  if (n == null) return null;
  if (n < 0 || c.overdue_risk) return <Pill kind="bad">{n < 0 ? "overdue" : "at risk"}</Pill>;
  return <Pill kind={n <= 7 ? "warn" : undefined}>{n === 0 ? "today" : `in ${n} day${n === 1 ? "" : "s"}`}</Pill>;
}

function Utilisation({ u }: { u: number }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
      <span className="bar-track" style={{ width: 70, display: "inline-block" }}><span className="bar-fill" style={{ width: `${Math.min(100, u * 100)}%`, background: u > 0.3 ? "var(--serious)" : "var(--s1)" }} /></span>
      {pct(u, 0)}
    </span>
  );
}

function AccountTile({ a }: { a: Account }) {
  const card = a.account_type === "card";
  const drift = num(a.anchor, "error");
  return (
    <Link href={accountHref(a.account_key)} className={`acct ${card ? "card-type" : ""} ${a.stale ? "stale" : ""}`}>
      <div className="acct-top">
        <div><div className="acct-name">{a.account}</div><div className="acct-meta">{card ? "Credit card" : "Bank account"} · as of {when(a.as_of || a.ts)}{a.owner && a.owner !== "self" ? ` · ${a.owner}` : ""}</div></div>
        {a.stale && <span className="pill warn">stale · {a.days_since_update}d</span>}
      </div>
      <div>
        <div className="acct-meta" style={{ marginBottom: 2 }}>{card ? "Outstanding" : "Balance"}</div>
        <div className="acct-bal">{paisa(accountValue(a))}</div>
      </div>
      <div className="acct-basis">{accountBasis(a)}{!card && drift != null && drift > 1 ? ` · roll-forward drift ${inr(drift)}` : ""}</div>
    </Link>
  );
}
