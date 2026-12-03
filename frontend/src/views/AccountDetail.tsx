import { useState } from "react";
import { useLocation } from "wouter";
import { useData, type Snapshot } from "../api/DataContext";
import { useTxns } from "../api/client";
import { num } from "../api/types";
import { GroupedBars } from "../charts/GroupedBars";
import { accountBasis, accountValue } from "../components/AccountsTable";
import { BarList } from "../components/BarList";
import { Ledger } from "../components/Ledger";
import { Card, ChartCard, Page, Pill, Section } from "../components/ui";
import { SERIES } from "../lib/colors";
import { full, monthLong, monthShort, paisa, when } from "../lib/format";
import { href } from "../lib/url";

export default function AccountDetail({ accountKey }: { accountKey: string }) {
  const [, navigate] = useLocation();
  const { data } = useData();
  const d = data as Snapshot;
  const a = d.accounts.accounts.find(x => x.account_key === accountKey);
  const meta = d.meta.accounts.find(x => x.key === accountKey);
  const name = a?.account || meta?.label || accountKey;
  const [month, setMonth] = useState<string | null>(null);
  const all = useTxns({ account: accountKey }, { limit: 1 });
  const list = useTxns({ account: accountKey, month: month || undefined }, { limit: 1 });
  const months = (all.data?.facets?.month || []).slice(-18);
  const card = a?.account_type === "card";
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Accounts", to: "/accounts" }, { label: name }]}
      eyebrow={card ? "Credit card" : a ? "Bank account" : "Account"} title={name}
      lede={a ? accountBasis(a) : "This account appears in transactions but has no balance record."}>
      {a && (
        <div className="hero" style={{ paddingTop: 0 }}>
          <div className="hero-number" style={{ fontSize: "clamp(40px, 7vw, 72px)", marginTop: 0 }}>{paisa(accountValue(a))}</div>
          <div className="hero-sub">
            <span>{card ? "Outstanding" : "Balance"} · as of {when(a.as_of || a.ts)}</span>
            {a.stale && <Pill kind="warn">stale</Pill>}
            {card && <span>Billed <b>{paisa(a.billed || 0)}</b>{a.statement_date ? ` on ${a.statement_date}` : ""} · unbilled <b>{paisa(a.unbilled || 0)}</b></span>}
            {!card && (num(a.anchor, "error") || 0) > 1 && <span>Roll-forward drift <b>{full(num(a.anchor, "error"))}</b> (alerts don’t cover every debit)</span>}{card && a.due_date && <span>Due <b>{when(a.due_date)}</b>{a.min_due ? ` · minimum ${full(a.min_due)}` : ""}</span>}
          </div>
        </div>
      )}
      <Section title="Money in and out" note="Click a month to list its transactions.">
        <div className="grid g-21">
          <ChartCard title="Monthly flow" legend={<div className="legend"><span className="lg"><i style={{ background: SERIES.income }} />In</span><span className="lg"><i style={{ background: SERIES.spend }} />Out</span></div>}
            chart={all.data ? <GroupedBars height={240} selected={month} onSelect={m => setMonth(month === m ? null : m)}
              cats={months.map(m => ({ key: m.key, label: monthLong(m.key), short: monthShort(m.key) }))}
              series={[{ key: "in", label: "In", color: SERIES.income, values: months.map(m => m.credit) }, { key: "out", label: "Out", color: SERIES.spend, values: months.map(m => m.debit) }]} />
              : <div className="empty">{all.error || "Loading…"}</div>} />
          <Card title="Where it goes" note={month ? monthLong(month) : "All time"}>
            <BarList items={(list.data?.facets?.category || []).filter(c => c.debit > 0).slice(0, 8).map(c => ({ key: c.key, label: c.label ?? c.key, value: c.debit, color: "var(--s2)" }))}
              onSelect={k => navigate(href("/activity", { account: accountKey, category: k, month: month || undefined }))} empty={list.loading ? "Loading…" : "No outgoing money."} />
          </Card>
        </div>
      </Section>
      <Section title="Transactions" note={month ? `Filtered to ${monthLong(month)} from the chart above.` : "Search, filter and sort this account’s ledger."}>
        <Ledger fixed={{ account: accountKey, month: month || undefined }} hideAccount title={month ? `Transactions · ${monthLong(month)}` : "Transactions"} pageSize={25} />
      </Section>
    </Page>
  );
}
