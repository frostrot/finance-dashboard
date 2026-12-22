import { useMemo, useState, type ReactNode } from "react";
import { Link, useLocation } from "wouter";
import { useAccountsWithClosed, useFire, useHistory } from "../api/client";
import { ClosedToggle } from "../components/Closed";
import { FiProgress } from "../components/FiProgress";
import { GettingStarted } from "../components/GettingStarted";
import { SinceYesterday } from "../components/SinceYesterday";
import { YearByYear } from "../components/YearByYear";
import { hasData, isSetupKind, setupSteps } from "../lib/setup";
import { useData, type Snapshot } from "../api/DataContext";
import type { Metric } from "../api/types";
import { AreaStack } from "../charts/AreaStack";
import { GroupedBars } from "../charts/GroupedBars";
import { AccountsTable } from "../components/AccountsTable";
import { BarList } from "../components/BarList";
import { Icon, type IconName } from "../components/icons";
import { Table } from "../components/Table";
import { Card, ChartCard, CountUp, Delta, Page, Section, Segmented, Stat } from "../components/ui";
import { classColor, classRank, SERIES } from "../lib/colors";
import { daysUntil, full, inr, isIncomplete, monthLong, monthShort, pct, signed, signedPct, when } from "../lib/format";
import { healthStatus } from "../lib/health";
import { linkHref } from "../lib/links";
import { href } from "../lib/url";

type Range = "1y" | "3y" | "5y" | "all";
const RANGES: { value: Range; label: string; days: number }[] = [
  { value: "1y", label: "1Y", days: 365 }, { value: "3y", label: "3Y", days: 1095 }, { value: "5y", label: "5Y", days: 1826 }, { value: "all", label: "All", days: 1e9 },
];

export const monthNote = (s: { status: string; gaps?: { label: string | null; key: string | null }[] }) =>
  s.status === "before_data" ? undefined : s.status === "partial" ? "month in progress" : s.status === "gaps" ? `no data from ${(s.gaps || []).map(g => g.label || g.key).join(", ") || "some accounts"}` : s.status === "missing" ? "no data this month" : undefined;

/** A metric's value in its unit, with the formula and inputs one hover away ("every number is traceable"). */
export function metricValue(m: Metric) {
  const v = typeof m.value === "number" ? m.value : null;
  return m.unit === "inr" ? inr(v) : m.unit === "ratio" ? pct(v, m.id === "xirr" ? 1 : 0) : v == null ? "—" : `${v.toFixed(1)} mo`;
}
export function metricTitle(m: Metric) {
  const inputs = Object.entries(m.inputs || {}).map(([k, v]) => `${k.replace(/_/g, " ")} ${typeof v === "number" ? (Math.abs(v) >= 100 ? full(v) : String(+v.toFixed(3))) : String(v)}`).join(", ");
  return `${m.formula}${inputs ? ` · ${inputs}` : ""}${m.window ? ` · ${m.window}` : ""}`;
}

export default function Overview() {
  const { data } = useData();
  const d = data as Snapshot, ov = d.overview;
  const [allMetrics, setAllMetrics] = useState(false);
  const metrics = ov.metrics.filter(m => m.id !== "net_worth");
  const link: Record<string, string> = { savings_rate_12m: "/cashflow", savings_rate_month: "/cashflow", burn: "/cashflow", essential_burn: "/cashflow", runway_months: "/accounts", liquid_assets: "/accounts",
    emergency_cover: "/accounts", card_outstanding: "/accounts#cards", xirr: "/investments", invested_share_12m: "/investments", committed_monthly: "/cashflow#recurring", categorised_share: "/activity?category=none" };
  const fire = useFire();
  const steps = setupSteps(d, fire.data);
  const ready = hasData(d);        // first run: hide sections that could only show ₹0 until data arrives
  return (
    <Page>
      <GettingStarted steps={steps} />
      <Hero d={d} />
      {ready && <SinceYesterday />}
      {ready && <Trend />}
      {ready && <YearByYear />}
      {ready && <Section title="Where it sits, and this month" note="Allocation against your targets, and how this month’s cash flow is pacing.">
        <div className="grid g-2"><Allocation d={d} /><ThisMonth d={d} /></div>
      </Section>}
      {(ready || d.overview.attention.some(a => !isSetupKind(a.kind)) || d.overview.upcoming.length > 0) && <Attention d={d} />}
      {ready && <div className="hide-phone">
      <Section title="Key numbers" note="Hover any number for its formula and inputs.">
        <div className="grid g-stats">
          {(allMetrics ? metrics : metrics.slice(0, 6)).map(m => (
            <span key={m.id} title={metricTitle(m)} style={{ display: "contents" }}>
              <Stat label={m.label} value={metricValue(m)} to={link[m.id]} toneOf={m.status === "critical" ? -1 : m.status === "good" ? 1 : m.id === "savings_rate_12m" || m.id === "savings_rate_month" ? (m.value as number | null) : null}
                note={<>{m.status && <span className={`status ${m.status === "good" ? "ok" : m.status === "critical" ? "bad" : "warn"}`} style={{ fontSize: 12 }}>{m.status} · </span>}{m.window || m.formula}</>} />
            </span>
          ))}
        </div>
        {metrics.length > 6 && <div style={{ marginTop: 14 }}><button className="link" onClick={() => setAllMetrics(v => !v)}>{allMetrics ? "Fewer numbers" : `All ${metrics.length} numbers`}</button></div>}
      </Section>
      <Section title="Accounts" note="Balance per bank account and amount due per card. Compare each with its bank app."
        actions={<Link href="/accounts" className="link">All accounts <Icon name="arrowRight" size={14} /></Link>}>
        <OverviewAccounts d={d} />
      </Section>
      </div>}
    </Page>
  );
}

function FiCard() {
  const f = useFire();
  if ((f.data && !f.data.configured) || (!f.data && f.error)) return (
    <Link href="/goal" className="fi-card" aria-label="Set a financial-independence goal">
      <span className="eyebrow">Goal · Financial independence</span>
      <span className="attn-text">No goal set yet.<small>Add the monthly passive income you want (today’s ₹) to config.json to see progress and a projection.</small></span>
    </Link>
  );
  if (!f.data) return <div className="fi-card" aria-busy="true" style={{ minHeight: 150 }} />;
  return (
    <Link href="/goal" className="fi-card" aria-label="Goal: financial independence">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}><span className="eyebrow">Goal · Financial independence</span><Icon name="arrowRight" size={14} className="attn-go" /></div>
      {f.data.configured && <FiProgress g={f.data} />}
    </Link>
  );
}

function Hero({ d }: { d: Snapshot }) {
  const n = d.overview.net_worth;
  return (
    <section className="hero hero-grid" aria-label="Net worth">
      <div>
      <div className="eyebrow">Net worth · {new Date(d.overview.asof).toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long" })}</div>
      <div className="hero-number" id="nw"><CountUp value={n.value} format={v => inr(v)} /></div>
      <div className="hero-sub">
        <Delta value={n.day_change}>{signed(n.day_change)} today</Delta>
        <span>Total gain <b className={n.gain >= 0 ? "up" : "down"}>{signed(n.gain)}</b> ({signedPct(n.invested ? n.gain / n.invested : null)})</span>
        <span>XIRR <b>{pct(n.xirr)}</b></span>
        {n.investments_change_30d != null && <span title={n.contributions_30d != null ? `${inr(n.contributions_30d)} of it is new money` : undefined}>30 days <b className={n.investments_change_30d >= 0 ? "up" : "down"}>{signed(n.investments_change_30d)}</b></span>}
      </div>
      <div className="split">
        <Link href="/investments" className="split-chip"><span>Investments</span><b>{inr(n.investments)}</b><Icon name="arrowRight" size={14} className="arrow" /></Link>
        <Link href="/accounts" className="split-chip"><span>Cash</span><b>{inr(n.cash)}</b><Icon name="arrowRight" size={14} className="arrow" /></Link>
        <Link href="/accounts#cards" className="split-chip"><span>Card dues</span><b>{inr(n.card_outstanding)}</b><Icon name="arrowRight" size={14} className="arrow" /></Link>
      </div>
      </div>
      <FiCard />
    </section>
  );
}

function Trend() {
  const [, navigate] = useLocation();
  const [range, setRange] = useState<Range>("all");
  const [focus, setFocus] = useState<string | null>(null);
  const h = useHistory("week");
  const days = RANGES.find(r => r.value === range)!.days;
  const hist = useMemo(() => {
    const cutoff = days > 1e5 ? "0000" : new Date(Date.now() - days * 864e5).toISOString().slice(0, 10);
    return (h.data?.points || []).filter(r => r.date >= cutoff);
  }, [h.data, days]);
  const keys = [...(h.data?.classes || [])].sort((a, b) => classRank(a) - classRank(b)).filter(k => hist.some(r => r.classes[k]));
  const first = hist[0], last = hist[hist.length - 1];
  const change = first && last ? last.value - first.value : null;
  const legend = (
    <div className="legend" role="group" aria-label="Asset classes: click to highlight">
      {keys.map(k => <button key={k} aria-pressed={focus === k} className={focus && focus !== k ? "dim" : ""} onClick={() => setFocus(f => (f === k ? null : k))}><i style={{ background: classColor(k) }} />{k}</button>)}
      <span className="lg"><i className="line" style={{ background: "var(--ink)" }} />Capital invested</span>
    </div>
  );
  const table = (
    <Table rows={[...hist].reverse().filter((_, i) => i % 4 === 0)} label="Net worth history"
      cols={[{ key: "date", label: "Date" }, ...keys.map(k => ({ key: k, label: k, num: true, render: (r: (typeof hist)[0]) => inr(r.classes[k]) })),
        { key: "value", label: "Investments", num: true, render: r => inr(r.value) }, { key: "invested", label: "Invested", num: true, render: r => inr(r.invested) },
        { key: "net_worth", label: "Net worth", num: true, render: r => inr(r.net_worth) }]} />
  );
  return (
    <Section title="How it has grown" note={<>Investments by asset class at actual historical prices; the dashed line is capital invested.{change != null && first ? <> Over this range: <b className={change >= 0 ? "up" : "down"}>{signed(change)}</b> since {when(first.date)}.</> : null}{h.data && !h.data.materialized ? " History is still being computed." : null}</>}
      actions={<Segmented label="Time range" options={RANGES.map(r => ({ value: r.value, label: r.label }))} value={range} onChange={setRange} />}>
      <ChartCard title="Investments over time" note="Hover to read any date. Click a band to open that asset class." legend={legend} table={table}
        chart={h.data ? <AreaStack rows={hist} keys={keys} focus={focus} onPick={k => navigate(href("/investments", { class: k }))} /> : <div className="empty" style={{ height: 320 }}>{h.error || "Loading…"}</div>} />
    </Section>
  );
}

function Allocation({ d }: { d: Snapshot }) {
  const [, navigate] = useLocation();
  const [hover, setHover] = useState<string | null>(null);
  // a class with nothing held and no target says nothing; targets (and their ticks) only when configured
  const al = [...d.overview.allocation].filter(a => a.value >= 1 || a.target != null).sort((a, b) => classRank(a.class) - classRank(b.class));
  const hasTargets = al.some(a => a.target != null);
  const max = Math.max(0.01, ...al.map(a => Math.max(a.pct, a.target || 0))) * 1.08;
  const go = (k: string) => navigate(k === "Cash" ? "/accounts" : href("/investments", { class: k }));
  return (
    <Card title={hasTargets ? "Allocation vs target" : "Allocation"} note={hasTargets ? "Bar = actual share · tick = your target. Click a class to open it." : "Share of each asset class. Click a class to open it."}>
      <div className={`segbar ${hover ? "has-hover" : ""}`} role="list" aria-label="Allocation">
        {al.filter(a => a.pct > 0).map(a => (
          <button key={a.class} role="listitem" style={{ flex: a.pct, background: classColor(a.class) }} title={`${a.class}: ${pct(a.pct, 1)} · ${inr(a.value)}`}
            aria-label={`${a.class} ${pct(a.pct, 1)}`} onMouseEnter={() => setHover(a.class)} onMouseLeave={() => setHover(null)} onClick={() => go(a.class)} />
        ))}
      </div>
      <BarList max={max} selected={hover} onSelect={go}
        items={al.map(a => ({
          key: a.class, label: a.class, value: a.pct, target: a.target, swatch: classColor(a.class), color: classColor(a.class),
          title: `${inr(a.value)}${a.target != null ? ` · target ${pct(a.target, 0)}` : ""}`,
          valueLabel: <>{pct(a.pct, 0)}{a.target != null && <span className={a.drift != null && Math.abs(a.drift) > 0.05 ? (a.drift > 0 ? "down" : "up") : "faint"}> / {pct(a.target, 0)}</span>}</>,
        }))} />
    </Card>
  );
}

function ThisMonth({ d }: { d: Snapshot }) {
  const [, navigate] = useLocation();
  const tm = d.overview.this_month;
  const ser = d.overview.series.filter(s => s.status !== "before_data").slice(-6);
  if (!tm) return <Card title="This month"><div className="empty">No bank or card transactions yet. Connect Gmail (see README) and this fills in automatically.</div></Card>;
  const budgets = (d.meta.settings.monthly_budget || {}) as Record<string, number>;
  const budget = Object.values(budgets).reduce((a, b) => a + (Number(b) || 0), 0);
  const early = tm.days_elapsed < 5;   // a projection from 1-4 days of spending is noise
  const scale = Math.max(early ? 0 : tm.projected_spend, tm.avg_spend || 0, tm.spend) * 1.1 || 1;
  const ref = tm.avg_spend;
  const row = d.overview.series.find(s => s.month === tm.month);
  return (
    <Card title="This month" note={`Day ${tm.days_elapsed} of ${tm.days_in_month}${row && isIncomplete(row.status) ? ` · ${monthNote(row)}` : ""}`}
      actions={<Link href={href("/cashflow", { month: tm.month })} className="link">Details <Icon name="arrowRight" size={14} /></Link>}>
      <div className="month-stats">
        <div><span>Income</span><b className="tnum">{inr(tm.income)}</b></div>
        <div><span>Spent</span><b className="tnum">{inr(tm.spend)}</b>{!early && <small>projected {inr(tm.projected_spend)}</small>}</div>
        <div><span>Invested</span><b className="tnum">{inr(tm.invested)}</b><small>from the trade ledger</small></div>
      </div>
      <div className="progress" aria-label={`Spent ${inr(tm.spend)}${ref ? `; usual month ${inr(ref)}` : ""}`}>
        {!early && <em style={{ left: 0, width: `${Math.min(100, tm.projected_spend / scale * 100)}%` }} />}
        <i style={{ width: `${tm.spend / scale * 100}%`, background: ref && (early ? tm.spend : tm.projected_spend) > ref * 1.15 ? "var(--down)" : undefined }} />
        {ref ? <b style={{ left: `${ref / scale * 100}%` }} title={`Usual month ${inr(ref)}`} /> : null}
      </div>
      <div className="stat-note" style={{ marginBottom: 18 }}>
        {early ? "Solid = spent so far (projection starts on the 5th)" : "Solid = spent · hatched = projected month-end"}{ref ? <> · tick = your usual {inr(ref)}{tm.avg_basis ? <span className="faint"> ({tm.avg_basis.replace(/^your usual:\s*/, "")})</span> : null}</> : null}{budget ? <> · budgets total {inr(budget)}</> : null}
      </div>
      <GroupedBars height={150} onSelect={m => navigate(href("/cashflow", { month: m }))} hint="Click to open this month"
        cats={ser.map(x => ({ key: x.month, label: monthLong(x.month), short: monthShort(x.month), status: x.status, note: monthNote(x) }))}
        series={[
          { key: "income", label: "Income", color: SERIES.income, values: ser.map(x => x.income) },
          { key: "spend", label: "Spending", color: SERIES.spend, values: ser.map(x => x.spend) },
        ]} />
    </Card>
  );
}

interface Item { level: "warn" | "tip" | "info" | "good"; text: ReactNode; sub?: ReactNode; to?: string; impact: number }
const ICON: Record<Item["level"], IconName> = { warn: "alert", tip: "bulb", info: "info", good: "check" };
const LEVEL: Record<string, Item["level"]> = { critical: "warn", serious: "warn", warning: "warn", info: "info", tip: "tip" };
const WEIGHT: Record<Item["level"], number> = { warn: 2, tip: 1, info: 0, good: -1 };
const GROUP_LABEL: Record<string, (n: number) => string> = {
  sip: n => `${n} SIPs missed or late this month`, unusual: n => `${n} unusual spends in the last 30 days`, stale_balance: n => `${n} accounts haven’t updated recently`,
  stale_price: n => `${n} holdings have out-of-date prices`, allocation: n => `${n} asset classes are off target`,
};
const GROUP_LINK: Record<string, string> = { sip: "/investments", unusual: "/cashflow#recurring", stale_balance: "/accounts", stale_price: "/investments", allocation: "/investments" };

function Attention({ d }: { d: Snapshot }) {
  const [all, setAll] = useState(false);
  const ov = d.overview;
  const hs = healthStatus(d.system);
  const items: Item[] = [];
  // RULINGS N9: warnings first, then by money impact; repeated kinds collapse into one line
  const byKind = new Map<string, typeof ov.attention>();
  for (const a of ov.attention) if (!isSetupKind(a.kind)) byKind.set(a.kind, [...(byKind.get(a.kind) || []), a]);
  for (const [kind, list] of byKind) {
    const to = (l: (typeof list)[number]) => (kind === "categorise" ? "/review" : linkHref(l.link));
    if (list.length > 2 && GROUP_LABEL[kind]) {
      const level = list.some(a => LEVEL[a.level] === "warn") ? "warn" : "info";
      items.push({ level, text: GROUP_LABEL[kind](list.length), sub: list.slice(0, 3).map(a => a.text).join(" · "), to: GROUP_LINK[kind], impact: list.reduce((x, a) => x + Math.abs(a.amount || 0), 0) });
    } else for (const a of list) items.push({ level: LEVEL[a.level] || "info", text: <>{a.text}{a.amount != null && (kind === "card_due" || kind === "unusual") ? <> · <b>{full(a.amount)}</b></> : null}</>, to: to(a), impact: Math.abs(a.amount || 0) + (kind === "card_due" ? 1e12 : 0) });
  }
  for (const l of d.liabilities.loans.filter(l => l.next && daysUntil(l.next) <= 10))
    items.push({ level: "warn", text: <>{l.name} <b>{full(l.emi)}</b> due {when(l.next!)}</>, sub: l.account.label, to: "/accounts#cards", impact: 1e12 + l.emi });
  if (hs.failingJobs) items.push({ level: "warn", text: <>{hs.failingJobs} sync job{hs.failingJobs > 1 ? "s are" : " is"} failing</>, to: "/health", impact: 0 });
  if (hs.mismatches) items.push({ level: "warn", text: <>{hs.mismatches} holding{hs.mismatches > 1 ? "s don’t" : " doesn’t"} match the depository statement</>, to: "/health#recon", impact: 0 });
  if (hs.verifyFailed) items.push({ level: "warn", text: <>{hs.verifyFailed} check{hs.verifyFailed > 1 ? "s" : ""} against your statements {hs.verifyFailed > 1 ? "don’t" : "doesn’t"} hold</>, to: "/health#verify", impact: 0 });
  if (hs.unparsed) items.push({ level: "info", text: <>{hs.unparsed} message{hs.unparsed > 1 ? "s" : ""} from banks or apps in the last 90 days weren’t understood</>, sub: "They are kept, never dropped. A parser can be added for them.", to: "/health#unparsed", impact: 0 });
  for (const i of ov.insights) items.push({ level: LEVEL[i.level] || "info", text: i.text, to: "/investments", impact: 0 });
  items.sort((a, b) => WEIGHT[b.level] - WEIGHT[a.level] || b.impact - a.impact);
  if (!items.length) items.push({ level: "good", text: "Nothing needs your attention.", impact: 0 });
  const shown = all ? items : items.slice(0, 5);
  return (
    <Section title="Needs attention" note="Dues first, then the biggest money at stake. Repeated alerts are grouped.">
      <div className="grid g-21">
        <Card>
          <div className="attn">
            {shown.map((it, i) => {
              const body = (<><span className={`attn-ic is-${it.level}`}><Icon name={ICON[it.level]} /></span><span className="attn-text">{it.text}{it.sub && <small>{it.sub}</small>}</span>{it.to ? <Icon name="chevronRight" className="attn-go" /> : <span />}</>);
              return it.to ? <Link key={i} href={it.to} className="attn-item">{body}</Link> : <div key={i} className="attn-item">{body}</div>;
            })}
          </div>
          {items.length > 5 && <div className="card-foot"><button className="link" onClick={() => setAll(v => !v)}>{all ? "Show fewer" : `Show all ${items.length}`}</button></div>}
        </Card>
        <Card title="Coming up" note="Expected from your recurring payments">
          {ov.upcoming.length ? (
            <div className="attn">{ov.upcoming.slice(0, 6).map((u, i) => (
              <div key={i} className="attn-item" style={{ gridTemplateColumns: "54px minmax(0,1fr) auto" }}>
                <span className="faint" style={{ fontSize: 13 }}>{when(u.date)}</span>
                <span className="attn-text">{u.merchant}<small>{u.type}</small></span>
                <span className={`tnum ${u.direction === "credit" ? "up" : ""}`} style={{ fontWeight: 600 }}>{u.direction === "credit" ? "+" : ""}{inr(u.amount)}</span>
              </div>
            ))}</div>
          ) : <div className="empty">Nothing expected in the next few weeks.</div>}
        </Card>
      </div>
    </Section>
  );
}



/** Accounts with the same closed-rows toggle as every other list (include_closed). */
function OverviewAccounts({ d }: { d: Snapshot }) {
  const [show, setShow] = useState(false);
  const all = useAccountsWithClosed(show);
  return (
    <Card>
      <div className="table-wrap"><AccountsTable accounts={show && all.data ? all.data.accounts : d.accounts.accounts} /></div>
      <ClosedToggle hidden={d.accounts.hidden_closed} show={show} toggle={() => setShow(v => !v)} noun="closed accounts" />
    </Card>
  );
}
