import { useMemo, useState } from "react";
import { useFire } from "../api/client";
import type { Assumption, GoalItem } from "../api/types";
import { field, str } from "../api/types";
import { FiProgress } from "../components/FiProgress";
import { ProjectionChart } from "../charts/ProjectionChart";
import { Table } from "../components/Table";
import { Card, ChartCard, Page, Pill, Section, Segmented, Stat } from "../components/ui";
import { full, inr, pct } from "../lib/format";

export function fmtAssumption(a: Assumption): string {
  const v = a.value;
  if (v == null || (Array.isArray(v) && !v.length)) return "not set";
  switch (a.unit) {
    case "inr": return full(Number(v));
    case "ratio": return pct(Number(v), 1);
    case "bool": return v ? "yes" : "no";
    case "list": return Array.isArray(v) ? v.join(", ") : String(v);
    case "year": return String(v);
    case "years": return `${v} years`;
    case "months": return `${v} months`;
    default: return String(v);
  }
}

export default function Goal() {
  const f = useFire();
  const goal = f.data;
  const g = goal && goal.configured ? goal : null;
  const [money, setMoney] = useState<"today" | "future">("today");
  const points = useMemo(() => (g?.projection || []).map(p => ({ year: p.year, corpus: money === "today" ? p.corpus_today : p.corpus_nominal, target: money === "today" ? p.target_today : p.target_nominal })), [g, money]);
  if (!g) {
    // not configured (FireGoalSetup): the API says where and how to set it
    const setup = goal && !goal.configured ? goal.setup : null;
    // the API sends the snippet as a JSON object (or a string); show it ready to paste into config.json
    const raw = field<unknown>(setup, "snippet");
    const snippet = typeof raw === "string" ? raw : raw ? JSON.stringify(raw, null, 2) : `{ "analytics": { "goals": { "fire": { "monthly_passive_income": 100000 } } } }`;
    return (
      <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Financial independence" }]} eyebrow="Goal" title="Financial independence"
        lede="Set the monthly passive income you want to live on, in today’s money, and this page shows how far you are, when you get there at your current pace, and every assumption behind it.">
        {setup || f.error ? (
          <div className="card" style={{ maxWidth: 720 }}>
            <div className="card-title">Set a goal</div>
            <p className="card-note" style={{ marginBottom: 12 }}>{str(setup, "explanation") || "Add this to config.json (the amount is per month, in today’s rupees). Everything else has a sensible default you can change later."}</p>
            <pre className="log">{snippet}</pre>
            {str(setup, "config_path") && <p className="faint" style={{ fontSize: 12.5, marginTop: 10 }}>Setting: <code>{str(setup, "config_path")}</code></p>}
            {f.error && <p className="faint" style={{ fontSize: 12.5, marginTop: 10 }}>Server said: {f.error}</p>}
          </div>
        ) : <div className="empty">Loading…</div>}
      </Page>
    );
  }
  const fiYear = g.fi_date ? Number(g.fi_date.slice(0, 4)) : null;
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Financial independence" }]} eyebrow="Goal" title="Financial independence"
      lede={<>Living on {full(g.monthly_passive_income)} a month of passive income, in today’s money, without working. Everything below is in today’s rupees unless it says otherwise; every assumption is listed at the end and can be changed in config.json.</>}>
      <div className="hero" style={{ paddingTop: 0 }}>
        <FiProgress g={g} big />
      </div>
      <div className="grid g-stats">
        <Stat label="Target corpus (today’s ₹)" value={inr(g.target_corpus_today)} note={`${full(g.monthly_passive_income)}/month × 12 ÷ ${pct(g.swr, 1)} withdrawal rate`} />
        {g.target_corpus_future != null && <Stat label="Target at FI (future ₹)" value={inr(g.target_corpus_future)} note={`the same target after ${pct(g.inflation, 0)} inflation until ${fiYear}`} />}
        <Stat label="Counted towards it" value={inr(g.investable_now)} note="investments + cash − card dues, see below" />
        <Stat label="Investing each month" value={inr(g.trailing_12m_net_investing)} note={g.window ? `net, ${g.window.from} to ${g.window.to} (${g.window.months} complete months)` : "net, last 12 months"} />
        <Stat label="Years to FI" value={g.years_to_fi == null ? "—" : g.years_to_fi.toFixed(1)} toneOf={g.years_to_fi == null ? -1 : null} note={g.fi_date ? `around ${new Date(g.fi_date).toLocaleDateString("en-IN", { month: "short", year: "numeric" })} at the current pace` : "not reached on the current pace"} />
        {g.required_monthly_investment != null && (g.target_year || g.target_age) && <Stat label={`Needed to retire by ${g.target_year ?? `age ${g.target_age}`}`} value={inr(g.required_monthly_investment)} note="per month, today’s ₹, at the assumed return" toneOf={g.required_monthly_investment > g.trailing_12m_net_investing ? -1 : 1} />}
      </div>
      <Section title="Projection" note={`Your investments grow at ${pct(g.real_return, 1)} above inflation with ${inr(g.trailing_12m_net_investing)} added each month. The line crosses the target when you can stop.`}
        actions={<Segmented label="Money" value={money} onChange={setMoney} options={[{ value: "today", label: "Today’s ₹" }, { value: "future", label: "Future ₹" }]} />}>
        <ChartCard title={money === "today" ? "In today’s money" : "In future rupees (after inflation)"} note="Hover to read any year."
          legend={<div className="legend"><span className="lg"><i style={{ background: "var(--accent)" }} />Projected investments</span><span className="lg"><i className="line" style={{ background: "var(--ink)" }} />Target corpus</span>{fiYear && <span className="lg"><i className="line" style={{ background: "var(--up)" }} />Financially independent</span>}</div>}
          chart={<ProjectionChart points={points} fiYear={fiYear} fiAt={g.years_to_fi != null && points.length ? points[0].year + g.years_to_fi : null} unitLabel={money === "today" ? "today’s ₹" : "future ₹"} />}
          table={<Table rows={points} label="Projection" rowKey={r => String(r.year)} cols={[
            { key: "year", label: "Year", render: r => String(r.year) },
            { key: "corpus", label: "Projected", num: true, render: r => inr(r.corpus) },
            { key: "target", label: "Target", num: true, render: r => inr(r.target) },
            { key: "gap", label: "Progress", num: true, sortValue: r => r.corpus / r.target, render: r => pct(r.corpus / r.target, 0) },
          ]} />} />
      </Section>
      <Section title="What counts" note="Only money that can fund spending counts. Locked retirement savings count, flagged, because they will be available by retirement age.">
        <div className="grid g-2">
          <Card title="Included">
            <Table<GoalItem> rows={g.breakdown.included || []} label="Included in the corpus" rowKey={r => r.key} cols={[
              { key: "label", label: "Asset", render: r => <span className="name">{r.label}{r.locked && <Pill kind="warn">locked</Pill>}</span> },
              { key: "value", label: "Value", num: true, render: r => inr(r.value) },
              { key: "reason", label: "", render: r => <span className="faint">{r.reason || ""}</span> },
            ]} />
          </Card>
          <Card title="Not counted">
            <Table<GoalItem> rows={g.breakdown.excluded || []} label="Excluded from the corpus" rowKey={r => r.key} empty="Nothing excluded." cols={[
              { key: "label", label: "Asset", render: r => <span className="name">{r.label}</span> },
              { key: "value", label: "Value", num: true, render: r => inr(r.value) },
              { key: "reason", label: "Why", wrap: true, render: r => <span className="faint">{r.reason}</span> },
            ]} />
          </Card>
        </div>
      </Section>
      <Section title="Assumptions" note="Every number above follows from these. Change any of them in config.json; defaults are marked.">
        <Card>
          <div className="assumptions">{g.assumptions.map(a => (
            <div key={a.key} className="assumption">
              <div><b>{a.label}</b> <Pill kind={a.source === "config" ? "ok" : undefined}>{a.source === "config" ? "your setting" : "default"}</Pill></div>
              <div className={`tnum assumption-v ${a.unit === "list" ? "list" : ""}`}>{fmtAssumption(a)}</div>
              <p className="muted">{a.explanation}</p>
              <code>{a.config_path}</code>
            </div>
          ))}</div>
          {Object.keys(g.formulas || {}).length > 0 && <div className="card-foot" style={{ display: "grid", gap: 4, justifyContent: "start" }}>
            <span className="subhead" style={{ margin: 0 }}>How it is computed</span>
            {Object.entries(g.formulas).map(([k, f]) => <span key={k} style={{ fontSize: 13 }}><code>{k}</code> = {f}</span>)}
          </div>}
        </Card>
      </Section>
    </Page>
  );
}

