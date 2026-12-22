import { useMemo, useState } from "react";
import { Link } from "wouter";
import { useCashflow, useRecurring, useTree, useTxns, type Filters } from "../api/client";
import { useData, type Snapshot } from "../api/DataContext";
import type { Facet } from "../api/types";
import { fromTree, num } from "../api/types";
import { GroupedBars } from "../charts/GroupedBars";
import { LineChart } from "../charts/LineChart";
import { accountHref } from "../components/AccountsTable";
import { ClosedToggle } from "../components/Closed";
import { BarList } from "../components/BarList";
import { Icon } from "../components/icons";
import { Ledger } from "../components/Ledger";
import { Table } from "../components/Table";
import { TreeTable } from "../components/TreeTable";
import { Card, ChartCard, Page, Pill, Section, Segmented, Stat } from "../components/ui";
import { SERIES } from "../lib/colors";
import { full, inr, isIncomplete, monthLong, monthShort, monthTiny, pct, signed, tone, when } from "../lib/format";
import { linkHref } from "../lib/links";
import { href, useQuery } from "../lib/url";
import { monthNote } from "./Overview";

type Range = "12m" | "24m" | "all";

export default function Cashflow() {
  const { data } = useData();
  const d = data as Snapshot;
  const [q, setQ] = useQuery();
  // in the first days of a month there is little to explore yet: default to the previous month
  const tm = d.overview.this_month;
  const thisMonth = tm?.month || d.meta.today.slice(0, 7);
  const prevMonth = (() => { const [y, m] = thisMonth.split("-").map(Number); const p = new Date(y, m - 2, 1); return `${p.getFullYear()}-${String(p.getMonth() + 1).padStart(2, "0")}`; })();
  const cur = tm && tm.days_elapsed < 5 ? prevMonth : thisMonth;
  const month = q.month && q.month !== "all" ? q.month : null;
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Cash flow" }]} eyebrow="Earning, spending, saving" title="Cash flow"
      lede="Income and spending from bank and card alerts and statements. Card bill payments and transfers between your own accounts are excluded.">
      <Tiles d={d} />
      <Trend month={month} category={q.category || null} onMonth={m => setQ({ month: q.month === m ? null : m })} />
      <Breakdown d={d} month={month || cur} cur={cur} />
      <Recurring d={d} />
    </Page>
  );
}

function Tiles({ d }: { d: Snapshot }) {
  const cf = useCashflow({ period: "12m" });
  const t = cf.data?.totals, tm = d.overview.this_month, lt = d.liabilities.totals;
  const early = tm ? tm.days_elapsed < 5 : true;
  const banks = d.accounts.accounts.filter(a => a.account_type === "bank");
  const asOf = banks.filter(b => !b.stale).map(b => b.as_of).sort().at(-1);
  return (
    <div className="grid g-stats">
      <Stat label="Cash in bank" value={full(d.accounts.totals.cash)} to="/accounts"
        note={`${asOf ? `as of ${when(asOf)}` : ""}${d.accounts.totals.cash_stale ? ` · incl. ${inr(d.accounts.totals.cash_stale)} in stale accounts` : ""}`} />
      <Stat label="Card dues · outstanding" value={full(num(lt, "card_outstanding"))} to="/accounts#cards" note={`${inr(num(lt, "card_billed"))} billed + ${inr(num(lt, "card_unbilled"))} unbilled`} />
      <Stat label={`Income · ${cf.data?.period.label || "12 months"}`} value={inr(t?.income)}
        note={t ? <>{t.complete_months} of {t.months} months complete{t.family_in ? <> · {inr(t.family_in)} from family kept separate (not income)</> : null}</> : undefined} />
      <Stat label="Net spending · 12 months" value={inr(t?.spend)}
        note={t ? <>{inr(t.spend / Math.max(1, t.months))}/mo avg{t.refunds || t.received_back ? <> · after {inr(t.refunds)} refunds and {inr(t.received_back)} received back</> : null}</> : undefined} />
      <Stat label="Savings rate · 12 months" value={pct(t?.savings_rate, 0)} toneOf={t?.savings_rate ?? null} note="(income − net spend) ÷ income" />
      <Stat label="Spent this month" value={inr(tm?.spend)} to={tm ? href("/cashflow", { month: tm.month }) : undefined}
        note={!tm ? undefined : early ? "projection starts on the 5th" : `on pace for ${inr(tm.projected_spend)}${tm.avg_spend ? ` · usual ${inr(tm.avg_spend)}` : ""}`} />
    </div>
  );
}

function Trend({ month, category, onMonth }: { month: string | null; category: string | null; onMonth: (m: string) => void }) {
  const [range, setRange] = useState<Range>("24m");
  const cf = useCashflow({ period: range, filters: category ? { category } : undefined });
  const catFacet = useTxns(category ? { category } : {}, { limit: 1 });
  const ser = useMemo(() => {
    const all = cf.data?.series || [];
    // never plot months before the ledger's first row (before_data), nor empty months before the data starts
    const real = all.filter(x => x.status !== "before_data");
    const first = real.findIndex(x => x.txn_count || x.income || x.spend || x.invested);
    return first < 0 ? [] : real.slice(first);
  }, [cf.data]);
  const catLabel = category ? catFacet.data?.facets?.category?.find(f => f.key === category)?.label || "Category" : null;
  const cats = ser.map(x => ({ key: x.month, label: monthLong(x.month), short: ser.length > 14 ? monthTiny(x.month) : monthShort(x.month), status: x.status, note: monthNote(x) }));
  const series = category
    ? [{ key: "cat", label: catLabel!, color: SERIES.spend, values: ser.map(x => x.spend) }]
    : [
      { key: "income", label: "Income", color: SERIES.income, values: ser.map(x => x.income) },
      { key: "spend", label: "Spending", color: SERIES.spend, values: ser.map(x => x.spend) },
      { key: "invested", label: "Invested", color: SERIES.invested, values: ser.map(x => Math.max(0, x.net_invested)) },
    ];
  const legend = <div className="legend">{series.map(s => <span key={s.key} className="lg"><i style={{ background: s.color }} />{s.label}</span>)}
    {ser.some(x => isIncomplete(x.status)) && <span className="lg"><i style={{ background: "repeating-linear-gradient(135deg, var(--ink-3) 0 2px, transparent 2px 4px)" }} />* incomplete month (hover for why)</span>}</div>;
  return (
    <Section title={category ? `${catLabel}, month by month` : "Month by month"}
      note={category ? "Spending in this category per month. Click a month to focus the breakdown and explorer below." : `Click a month to explore it below. ${cf.data?.note || "Investments come from the trade ledger, so SIPs debited without an alert still count."}`}
      actions={<Segmented label="Range" value={range} onChange={setRange} options={[{ value: "12m", label: "12M" }, { value: "24m", label: "24M" }, { value: "all", label: "All" }]} />}>
      <div className="grid g-21">
        <ChartCard title={category ? `${catLabel} spending` : "Income, spending and investing"} legend={legend}
          chart={cf.data ? <GroupedBars cats={cats} series={series} selected={month} onSelect={onMonth} height={280} /> : <div className="empty" style={{ height: 280 }}>{cf.error || "Loading…"}</div>}
          table={<Table rows={[...ser].reverse()} label="Monthly cash flow" cols={[
            { key: "month", label: "Month", render: r => <>{monthLong(r.month)} {isIncomplete(r.status) && <Pill kind="warn">{r.status}</Pill>}</> },
            { key: "income", label: "Income", num: true, render: r => full(r.income) },
            { key: "spend", label: "Net spend", num: true, render: r => full(r.spend) },
            { key: "refunds", label: "Refunds", num: true, render: r => full(r.refunds) },
            { key: "received_back", label: "Received back", num: true, render: r => full(r.received_back) },
            { key: "family_in", label: "From family", num: true, render: r => full(r.family_in) },
            { key: "savings", label: "Saved", num: true, render: r => <span className={tone(r.savings)}>{signed(r.savings, full)}</span> },
            { key: "net_invested", label: "Invested", num: true, render: r => full(r.net_invested) },
            { key: "savings_rate", label: "Rate", num: true, render: r => pct(r.savings_rate, 0) },
          ]} />} />
        <Card title="Savings rate" note="(income − spending) ÷ income, complete months only; blank where a month is partial or has no real income">
          <LineChart points={ser.map(x => ({ key: x.month, label: monthLong(x.month), short: monthShort(x.month), v: x.status === "complete" && x.income > 0 ? x.savings_rate : null }))} label="Savings rate" color="var(--s3)" height={250} selected={month} onSelect={onMonth} />
        </Card>
      </div>
    </Section>
  );
}

/** Spending and income hierarchies for one month (RULINGS C2). */
function Breakdown({ d, month, cur }: { d: Snapshot; month: string; cur: string }) {
  const [q, setQ] = useQuery();
  const view = q.view === "explore" ? "explore" : "tree";
  // "vs your usual" (the API's average of recent complete months); "% of budget" appears only where a budget is set
  const sp = useTree("spending", { period: month, compare: "avg,prev" });
  const inc = useTree("income", { period: month, compare: "prev" });
  const status = d.meta.months.find(m => m.month === month);
  const spRoot = useMemo(() => (sp.data ? { ...fromTree(sp.data.tree, "avg"), label: "Spending" } : null), [sp.data]);
  const incRoot = useMemo(() => (inc.data ? { ...fromTree(inc.data.tree), label: "Income" } : null), [inc.data]);
  return (
    <Section title={`Where it went · ${monthLong(month)}`} id="explore"
      note={<>{view === "tree" ? "Expand a group, then a category, then a merchant to see its transactions." : "Click a group, category, merchant, card or payment method to narrow everything else."} Pick another month in the chart above.{status && isIncomplete(status.status) && <> <Pill kind="warn">{monthNote(status)}</Pill></>}</>}
      actions={<div style={{ display: "flex", gap: 14, alignItems: "center" }}><Link className="link" href="/review">Categorise unclassified spend <Icon name="arrowRight" size={14} /></Link>
        <Segmented label="View" value={view} onChange={v => setQ({ view: v === "tree" ? null : v }, { replace: true })} options={[{ value: "tree", label: "Hierarchy" }, { value: "explore", label: "Cross-filter" }]} /></div>}>
      {view === "explore" ? <Explorer cur={cur} /> : (
      <div className="grid g-2">
        <Card title="Spending" note={`Group → category → merchant → transactions · net of refunds${spRoot ? ` · total ${inr(spRoot.value)}` : ""}`}>
          <TreeTable root={spRoot} loading={sp.loading} error={sp.error} compareLabel="vs your usual" deltaGood="down" />
        </Card>
        <Card title="Income" note={`Source → category → payer → transactions${incRoot ? ` · total ${inr(incRoot.value)}` : ""}`}>
          <TreeTable root={incRoot} loading={inc.loading} error={inc.error} param="ipath" compareLabel="vs last month" deltaGood="up" />
        </Card>
      </div>)}
    </Section>
  );
}

const FILTER_LABEL: Record<string, string> = { month: "Month", group: "Group", category: "Category", merchant: "Merchant", account: "Account", rail: "Paid via" };

/** The cross-filter power tool: month × group × category × merchant × account × rail. */
function Explorer({ cur }: { cur: string }) {
  const [q, setQ] = useQuery();
  const { data } = useData();
  const month = q.month === "all" ? null : q.month || cur;
  const filters: Filters = { kind: "spend", month: month || undefined, group: q.group, category: q.category, merchant: q.merchant, account: q.account, rail: q.rail };
  const res = useTxns(filters, { limit: 1 });
  const f = res.data?.facets;
  const labels = new Map<string, string>();
  for (const [dim, list] of Object.entries(f || {})) for (const x of list) labels.set(`${dim}:${x.key}`, x.label ?? x.key);
  const toggle = (k: string, v: string) => setQ({ [k]: q[k] === v ? null : v }, { replace: true });
  const bars = (dim: string, color: string, n = 8) => (f?.[dim] || []).filter((x: Facet) => x.debit > 0).slice(0, n).map((x: Facet) => ({ key: x.key, label: x.label ?? x.key, value: x.debit, color, title: `${x.n} transactions` }));
  const keys = ["group", "category", "merchant", "account", "rail"] as const;
  const active = keys.filter(k => q[k]);
  const months = [...(data?.meta.months || [])].reverse().filter(m => m.status !== "missing" && m.status !== "before_data");
  return (
    <>
      <div className="active-filters">
        <select className="select" aria-label="Month" value={month || "all"} onChange={e => setQ({ month: e.target.value === cur ? null : e.target.value }, { replace: true })}>
          <option value="all">All months</option>
          {months.map(s => <option key={s.month} value={s.month}>{monthLong(s.month)}{isIncomplete(s.status) ? " *" : ""}</option>)}
        </select>
        {active.map(k => <button key={k} className="chip filter" onClick={() => setQ({ [k]: null }, { replace: true })} aria-label={`Remove ${FILTER_LABEL[k]} filter`}>{FILTER_LABEL[k]}: {labels.get(`${k}:${q[k]}`) || "…"} <span className="x">×</span></button>)}
        {active.length > 0 && <button className="link" onClick={() => setQ(Object.fromEntries(keys.map(k => [k, null])), { replace: true })}>Clear filters</button>}
        {res.data && <span className="totals" style={{ marginLeft: "auto", marginBottom: 0 }}><span><b>{full(res.data.debit)}</b> spent</span><span><b>{res.data.total}</b> transactions</span></span>}
      </div>
      <div className={`grid g-2 ${res.loading ? "loading-dim" : ""}`}>
        <div className="grid" style={{ alignContent: "start" }}>
          <Card title="By group"><BarList items={bars("group", "var(--accent)")} selected={q.group || null} onSelect={k => toggle("group", k)} empty={res.loading ? "Loading…" : "Nothing here."} /></Card>
          <Card title="By category" note="Click to filter; click again to clear">
            <BarList items={bars("category", "var(--s1)", 12)} selected={q.category || null} onSelect={k => toggle("category", k)} empty={res.loading ? "Loading…" : "No spending for this selection."} />
          </Card>
        </div>
        <div className="grid" style={{ alignContent: "start" }}>
          <Card title="By merchant" note="Top merchants for this selection">
            <BarList items={bars("merchant", "var(--s2)")} selected={q.merchant || null} onSelect={k => toggle("merchant", k)} empty={res.loading ? "Loading…" : "Nothing here."} />
          </Card>
          <Card title="By card or account" actions={q.account ? <Link className="link" href={accountHref(q.account)}>Open account <Icon name="arrowRight" size={14} /></Link> : undefined}>
            <BarList items={bars("account", "var(--s1)")} selected={q.account || null} onSelect={k => toggle("account", k)} empty={res.loading ? "Loading…" : "Nothing here."} />
          </Card>
          <Card title="Paid via" note="Card, UPI, NACH…"><BarList items={bars("rail", "var(--s3)")} selected={q.rail || null} onSelect={k => toggle("rail", k)} empty={res.loading ? "Loading…" : "Nothing here."} /></Card>
        </div>
      </div>
      <div style={{ marginTop: 20 }}>
        <Ledger fixed={filters} title="Transactions in this selection" pageSize={10} />
      </div>
    </>
  );
}

function Recurring({ d }: { d: Snapshot }) {
  const rec = useRecurring();
  const unusual = d.overview.attention.filter(a => a.kind === "unusual");
  const summary = rec.data?.summary || {};
  const changes = (summary.price_changes as { merchant?: string; from?: number; to?: number }[] | undefined) || [];
  const [ended, setEnded] = useState(false);
  const debits = (rec.data?.streams || []).filter(s => s.direction === "debit");
  const streams = debits.filter(s => ended || s.status !== "stopped");
  return (
    <Section title="Recurring and unusual" id="recurring" note={<>Commitments that repeat, and spends that stand out.{num(summary, "committed_monthly_out") != null && <> Committed each month: <b>{full(num(summary, "committed_monthly_out"))}</b>.</>}</>}>
      <div className="grid g-21">
          <Card title="Subscriptions, bills and rent" note="Charged at a regular interval with a stable amount">
            <div className="table-wrap"><Table rows={streams} empty={rec.loading ? "Loading…" : "No recurring payments detected."} label="Recurring payments" rowKey={r => r.key} cols={[
              { key: "merchant", label: "Merchant", render: r => <Link className="name" href={href("/activity", Object.fromEntries(Object.entries(r.filters).map(([k, v]) => [k, String(v)])))}>{r.merchant}</Link> },
              { key: "type", label: "Type", render: r => <Pill>{r.type}</Pill> },
              { key: "amount", label: "Amount", num: true, render: r => <>{full(r.amount)}{r.amount_change ? <span className="down" title="price changed"> ▲{inr(r.amount_change)}</span> : null}</> },
              { key: "next", label: "Next", render: r => <span className="muted">{r.next ? when(r.next) : "—"}{r.status !== "active" && <Pill kind="warn">{r.status}</Pill>}</span> },
              { key: "annual", label: "Per year", num: true, render: r => inr(r.annual) },
            ]} /></div>
            <ClosedToggle hidden={debits.filter(x => x.status === "stopped").length} show={ended} toggle={() => setEnded(v => !v)} noun="ended" />
            {changes.length > 0 && <div className="stat-note" style={{ marginTop: 10 }}>Price changes: {changes.map(c => `${c.merchant} ${inr(c.from)} → ${inr(c.to)}`).join(" · ")}</div>}
          </Card>
          <Card title="Unusual" note="Spends far above the usual for their category">
            {unusual.length ? <div className="attn">{unusual.map((a, i) => <Link key={i} href={linkHref(a.link) || "/activity"} className="attn-item" style={{ gridTemplateColumns: "minmax(0,1fr) auto" }}><span className="attn-text">{a.text}{a.amount != null && <small>{full(a.amount)}</small>}</span><Icon name="chevronRight" className="attn-go" /></Link>)}</div> : <div className="empty">Nothing unusual.</div>}
          </Card>
      </div>
    </Section>
  );
}
