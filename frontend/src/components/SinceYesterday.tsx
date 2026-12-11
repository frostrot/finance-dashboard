import { Link } from "wouter";
import { useMoves } from "../api/client";
import type { MoveClass, MoveRow, Moves } from "../api/types";
import { classColor } from "../lib/colors";
import { inr, signed, when } from "../lib/format";
import { href } from "../lib/url";
import { Table } from "./Table";
import { Card, Section, Stat } from "./ui";

const BUCKETS: { key: keyof NonNullable<Moves["buckets"]>; label: string; note: string }[] = [
  { key: "market", label: "Market moves", note: "held units × price change" },
  { key: "new_trades", label: "New trades", note: "dated after the baseline day" },
  { key: "back_dated", label: "Back-dated data", note: "older trades that arrived since: imports, corrections" },
  { key: "cash", label: "Cash and cards", note: "bank balances less card dues" },
  { key: "other", label: "Not attributed", note: "EPF/NPS/PPF valuations, unpriced holdings, removed or changed trades" },
];

/** What moved net worth since the last daily snapshot, split so a price move never hides a data change. */
export function SinceYesterday() {
  const m = useMoves();
  const d = m.data;
  if (!d) return m.error ? <Section title="Since yesterday"><Card><div className="empty">{m.error}</div></Card></Section> : null;
  if (!d.available || !d.buckets || d.change == null)
    return <Section title="Since yesterday"><Card><div className="empty">{d.note || "Unknown: there is no earlier daily snapshot to compare with."}</div></Card></Section>;
  const b = d.buckets;
  const big = Math.max(1000, Math.abs(d.change) * 0.25);
  const dataRows = d.rows.filter(r => Math.abs(r.back_dated) >= 1 || Math.abs(r.other) >= 1);
  return (
    <Section title="Since yesterday"
      note={<>Net worth <b className={d.change >= 0 ? "up" : "down"}>{signed(d.change)}</b> against the valuation as seen on {when(d.base_date!)} ({inr(d.base_net_worth)}). The parts below add up to it.{d.note ? <> {d.note}</> : null}</>}>
      <div className="grid g-stats">
        {BUCKETS.map(x => (
          <span key={x.key} title={x.note} style={{ display: "contents" }}>
            <Stat label={x.label} value={signed(b[x.key])} toneOf={b[x.key]}
              note={x.key === "back_dated" && Math.abs(b.back_dated) >= big ? <span className="status warn" style={{ fontSize: 12 }}>large: check it is real</span> : x.note} />
          </span>
        ))}
      </div>
      {dataRows.length > 0 && (
        <Card title="Changed by data, not prices" note="Old-dated trades from statements or messages stored after the baseline, and units that changed with no trade behind them. A sudden jump here is worth checking against the statement." style={{ marginTop: 16 }}>
          <Table rows={dataRows} label="Back-dated changes" rowKey={r => r.instrument.key || r.instrument.label || ""}
            cols={[{ key: "instrument", label: "Holding", render: r => <HoldingLink r={r} /> },
              { key: "units", label: "Units", num: true, render: r => `${fmtUnits(r.units_then)} → ${fmtUnits(r.units_now)}` },
              { key: "back_dated", label: "Back-dated trades", num: true, render: r => signed(r.back_dated) },
              { key: "other", label: "No trade behind it", num: true, render: r => signed(r.other) }]} />
        </Card>
      )}
      <div className="grid g-2" style={{ marginTop: 16 }}>
        <MoverCard title="Top gainers" rows={d.gainers} empty="No holding rose on price." />
        <MoverCard title="Top losers" rows={d.losers} empty="No holding fell on price." />
      </div>
      <Card title="By asset class" note="The same split per class. “Not attributed” is what the ledger cannot explain from prices and trades." style={{ marginTop: 16 }}>
        <Table<MoveClass> rows={d.classes.filter(c => Math.abs(c.change) >= 1 || Math.abs(c.other) >= 1)} label="Moves by asset class" rowKey={c => c.class}
          empty="No class moved."
          cols={[{ key: "class", label: "Class", render: c => <><i style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, marginRight: 6, background: classColor(c.class) }} /> {c.class}</> },
            { key: "change", label: "Change", num: true, render: c => <b className={tone(c.change)}>{signed(c.change)}</b> },
            { key: "market", label: "Market", num: true, render: c => signed(c.market) },
            { key: "new_trades", label: "New trades", num: true, render: c => signed(c.new_trades) },
            { key: "back_dated", label: "Back-dated", num: true, render: c => signed(c.back_dated) },
            { key: "other", label: "Not attributed", num: true, render: c => signed(c.other) }]} />
      </Card>
    </Section>
  );
}

function MoverCard({ title, rows, empty }: { title: string; rows: MoveRow[]; empty: string }) {
  return (
    <Card title={title} note="By price move on units held at the baseline">
      {rows.length ? (
        <div className="attn">{rows.map(r => (
          <div key={r.instrument.key || r.instrument.label} className="attn-item" style={{ gridTemplateColumns: "minmax(0,1fr) auto" }}>
            <span className="attn-text"><HoldingLink r={r} /><small>{r.class}{r.platform ? ` · ${r.platform}` : ""}{r.price_then ? ` · ${signedPctOf(r)}` : ""}</small></span>
            <span className={`tnum ${tone(r.market)}`} style={{ fontWeight: 600 }}>{signed(r.market)}</span>
          </div>
        ))}</div>
      ) : <div className="empty">{empty}</div>}
    </Card>
  );
}

const HoldingLink = ({ r }: { r: MoveRow }) =>
  r.instrument.key ? <Link href={href("/investments", { holding: r.instrument.key })}>{r.instrument.label}</Link> : <>{r.instrument.label || "Unknown"}</>;
const tone = (v: number) => (v > 0 ? "up" : v < 0 ? "down" : "");
const fmtUnits = (u: number) => (Math.abs(u) >= 100 ? u.toLocaleString("en-IN", { maximumFractionDigits: 0 }) : String(+u.toFixed(3)));
const signedPctOf = (r: MoveRow) => {
  const p = r.price_now! / r.price_then! - 1;
  return `${p >= 0 ? "+" : ""}${(p * 100).toFixed(2)}%`;
};
