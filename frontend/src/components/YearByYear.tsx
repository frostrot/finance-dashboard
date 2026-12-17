import { useState } from "react";
import { useYearly } from "../api/client";
import type { YearRow } from "../api/types";
import { YearBars } from "../charts/YearBars";
import { SERIES } from "../lib/colors";
import { inr, signed, signedPct, when } from "../lib/format";
import { Table } from "./Table";
import { Card, ChartCard, Section, Segmented } from "./ui";

type Basis = "calendar" | "fy";
const H = {
  start: "What your investments were worth the day before the year began.",
  added: "Money you put in during the year, less what you took out (purchases minus sales, SIPs and EPF contributions included).",
  growth: "What the market and interest added: end value − start value − money added. Negative means the year lost money.",
  pct: "Growth ÷ (start value + half the money added). Money added during the year was invested for about half of it on average.",
  end: "What your investments were worth on the year's last day (today, for the year still running).",
};

/** Investments year by year: how much of each year's change was your own money, and how much was growth. */
export function YearByYear() {
  const [basis, setBasis] = useState<Basis>("calendar");
  const y = useYearly(basis);
  const rows = y.data?.rows ?? [];
  const chart = y.data
    ? <YearBars years={rows.map(r => ({ key: r.label, label: basis === "fy" ? r.label.replace("FY ", "") : r.label, added: r.money_added, growth: r.growth, partial: r.partial, pct: r.growth_pct == null ? undefined : signedPct(r.growth_pct) }))}
        addedColor={SERIES.invested} upColor="var(--up)" downColor="var(--down)" />
    : <div className="empty" style={{ height: 260 }}>{y.error || "Loading…"}</div>;
  const table = (
    <Table<YearRow> rows={[...rows].reverse()} label="Investments year by year" rowKey={r => r.label}
      cols={[{ key: "label", label: "Year", render: r => <span title={`${when(r.start)} to ${when(r.end)}`}>{r.label}{r.partial ? " (so far)" : ""}</span> },
        { key: "start_value", label: <Hint text={H.start}>Start</Hint>, num: true, render: r => <span title={H.start}>{inr(r.start_value)}</span> },
        { key: "money_added", label: <Hint text={H.added}>Added</Hint>, num: true, render: r => <span title={H.added}>{signed(r.money_added)}</span> },
        { key: "growth", label: <Hint text={H.growth}>Growth</Hint>, num: true, render: r => <b title={H.growth} className={r.growth >= 0 ? "up" : "down"}>{signed(r.growth)}</b> },
        { key: "growth_pct", label: <Hint text={H.pct}>Growth %</Hint>, num: true, render: r => <span title={H.pct}>{r.growth_pct == null ? "—" : signedPct(r.growth_pct)}</span> },
        { key: "end_value", label: <Hint text={H.end}>End</Hint>, num: true, render: r => <span title={H.end}>{inr(r.end_value)}</span> }]} />
  );
  const legend = (
    <div className="legend">
      <span className="lg" title={H.added}><i style={{ background: SERIES.invested }} />Money added</span>
      <span className="lg" title={H.growth}><i style={{ background: "var(--up)" }} />Growth</span>
      <span className="lg" title={H.growth}><i style={{ background: "var(--down)" }} />Loss</span>
    </div>
  );
  return (
    <Section title="Investments, year by year"
      note={<>How much of each year’s change was your own money and how much was growth. Investments only: past cash balances aren’t recorded. * = year still running.</>}
      actions={<Segmented label="Year basis" options={[{ value: "calendar", label: "Calendar" }, { value: "fy", label: "Financial year" }]} value={basis} onChange={setBasis} />}>
      <ChartCard title={basis === "fy" ? "Each financial year (April to March)" : "Each calendar year"} note="Hover a year for its numbers." legend={legend} chart={chart} />
      {rows.length > 0 && <Card title="Year by year, in numbers" note="Hover a column heading for what it means." style={{ marginTop: 16 }}><div className="table-wrap">{table}</div></Card>}
    </Section>
  );
}

const Hint = ({ text, children }: { text: string; children: string }) =>
  <span title={text} style={{ textDecoration: "underline dotted", textUnderlineOffset: 3, cursor: "help" }}>{children}</span>;
