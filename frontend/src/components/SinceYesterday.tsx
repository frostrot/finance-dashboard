import { Link } from "wouter";
import { useMoves } from "../api/client";
import type { MoveClass, MoveRow, Moves } from "../api/types";
import { classColor } from "../lib/colors";
import { inr, signed, when } from "../lib/format";
import { href } from "../lib/url";
import { Table } from "./Table";
import { Card, Section, Stat } from "./ui";

type Buckets = NonNullable<Moves["buckets"]>;
const SHOWN = 1;                                   // ₹: below this a part is noise and stays hidden

/** The parts of the change, in plain words. `always` parts show even at ₹0; the rest only when they moved. */
const PARTS: { key: keyof Buckets; label: string; hint: string; always?: boolean }[] = [
  { key: "market", label: "Markets", always: true,
    hint: "Prices of what you already held yesterday went up or down. Units held yesterday × today's price change." },
  { key: "interest", label: "Interest", always: true,
    hint: "EPF, NPS and PPF grew: interest accruing day by day, or a new statement value. Money you put in is not counted here." },
  { key: "spending_income", label: "Spending & income",
    hint: "Your bank balances and card dues changed by this much after taking out the money moved into investments: day-to-day spending, salary, refunds." },
  { key: "back_dated", label: "Data corrections",
    hint: "A statement added, corrected or removed an older trade since yesterday. Not a real gain or loss; a big one is worth checking." },
  { key: "unexplained", label: "Unexplained",
    hint: "What the parts above don't account for, e.g. a holding with no price. Should be close to ₹0." },
];

/** What moved net worth since the last daily snapshot, in one sentence, with money moved between own accounts netted out. */
export function SinceYesterday() {
  const m = useMoves();
  const d = m.data;
  if (!d) return m.error ? <Section title="Since yesterday"><Card><div className="empty">{m.error}</div></Card></Section> : null;
  if (!d.available || !d.buckets || d.change == null)
    return <Section title="Since yesterday"><Card><div className="empty">{d.note || "Unknown: there is no earlier daily snapshot to compare with."}</div></Card></Section>;
  const b = d.buckets;
  const parts = PARTS.filter(p => p.always || Math.abs(b[p.key]) >= SHOWN);
  const causes = parts.filter(p => Math.abs(b[p.key]) >= SHOWN).sort((x, y) => Math.abs(b[y.key]) - Math.abs(b[x.key]));
  const big = Math.max(1000, Math.abs(d.change) * 0.25);
  const dataRows = d.rows.filter(r => Math.abs(r.back_dated) >= 1);
  const t = d.transfer;
  return (
    <Section title="Since yesterday"
      note={<>Compared with your net worth as seen on {when(d.base_date!)} ({inr(d.base_net_worth)}). Hover any figure for what it means.{d.note ? <> {d.note}</> : null}</>}>
      <Card>
        <p className="lede" style={{ margin: 0, fontSize: 20, lineHeight: 1.4 }}>
          <b className={d.change >= 0 ? "up" : "down"}>{Math.abs(d.change) < SHOWN ? "No change" : `${d.change >= 0 ? "Up" : "Down"} ${inr(Math.abs(d.change))}`}</b> since yesterday
          {causes.length > 0 && <>: {causes.map((p, i) => <span key={p.key} title={p.hint}>{i ? " · " : ""}{p.label.toLowerCase()} {signed(b[p.key])}</span>)}</>}.
        </p>
        {t && Math.abs(t.amount) >= SHOWN && <TransferLine t={t} />}
      </Card>
      <div className="grid g-stats" style={{ marginTop: 16 }}>
        {parts.map(p => (
          <span key={p.key} title={p.hint} style={{ display: "contents" }}>
            <Stat label={p.label} value={signed(b[p.key])} toneOf={b[p.key]}
              note={p.key === "back_dated" && Math.abs(b.back_dated) >= big ? <span className="status warn" style={{ fontSize: 12 }}>large: check it is real</span>
                : p.key === "unexplained" && Math.abs(b.unexplained) >= big ? <span className="status warn" style={{ fontSize: 12 }}>large: worth a look</span> : undefined} />
          </span>
        ))}
      </div>
      {dataRows.length > 0 && (
        <Card title="Changed by data, not prices" note="Units that changed with no new trade behind them: a statement adding, correcting or removing an older trade. A sudden jump here is worth checking against the statement." style={{ marginTop: 16 }}>
          <Table rows={dataRows} label="Back-dated changes" rowKey={r => r.instrument.key || r.instrument.label || ""}
            cols={[{ key: "instrument", label: "Holding", render: r => <HoldingLink r={r} /> },
              { key: "units", label: "Units", num: true, render: r => `${fmtUnits(r.units_then)} → ${fmtUnits(r.units_now)}` },
              { key: "back_dated", label: "Value", num: true, render: r => signed(r.back_dated) }]} />
        </Card>
      )}
      <div className="grid g-2" style={{ marginTop: 16 }}>
        <MoverCard title="Top gainers" rows={d.gainers} empty="No holding rose on price." />
        <MoverCard title="Top losers" rows={d.losers} empty="No holding fell on price." />
      </div>
      <Card title="By asset class" note="The same story per class. Hover a column heading for what it means." style={{ marginTop: 16 }}>
        <div className="table-wrap"><Table<MoveClass> rows={d.classes.filter(c => Math.abs(c.change) >= 1 || Math.abs(c.unexplained) >= 1)} label="Moves by asset class" rowKey={c => c.class}
          empty="No class moved."
          cols={[{ key: "class", label: "Class", render: c => <><i style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, marginRight: 6, background: classColor(c.class) }} /> {c.class}</> },
            { key: "change", label: <Hint text="How much this class's value changed since yesterday, all causes together.">Change</Hint>, num: true, render: c => <b className={tone(c.change)}>{signed(c.change)}</b> },
            { key: "market", label: <Hint text="Price moves on what you already held yesterday.">Markets</Hint>, num: true, render: c => signed(c.market) },
            { key: "new_trades", label: <Hint text="Money you put in (or took out) since yesterday: it came from your bank, so it is not a gain.">Money in</Hint>, num: true, render: c => signed(c.new_trades) },
            { key: "interest", label: <Hint text="EPF/NPS/PPF interest or a new statement value.">Interest</Hint>, num: true, render: c => signed(c.interest) },
            { key: "back_dated", label: <Hint text="Older trades imported, corrected or removed since yesterday.">Data corrections</Hint>, num: true, render: c => signed(c.back_dated) },
            { key: "unexplained", label: <Hint text="What the other columns don't account for. Should be close to ₹0.">Unexplained</Hint>, num: true, render: c => signed(c.unexplained) }]} /></div>
      </Card>
    </Section>
  );
}

/** "₹50k moved from your bank into 3 mutual-fund purchases (₹17.5k still waiting for units). No effect on net worth." */
function TransferLine({ t }: { t: NonNullable<Moves["transfer"]> }) {
  const into = t.amount >= 0;
  // "Mutual Funds" -> "mutual fund", "US Stocks" -> "US stock": the class read as a noun
  const what = t.classes.length === 1 ? t.classes[0].replace(/s$/, "").split(" ").map(w => (w === w.toUpperCase() ? w : w.toLowerCase())).join(" ") : "investment";
  const n = `${t.count} ${what} ${into ? "purchase" : "sale"}${t.count === 1 ? "" : "s"}`;
  const list = t.rows.map(r => `${r.instrument.label}: ${inr(Math.abs(r.new_trades))}${r.at_cost ? " (not priced yet)" : ""}`).join("\n");
  return (
    <p style={{ margin: "8px 0 0", color: "var(--ink-2)" }} title={list}>
      {inr(Math.abs(t.amount))} moved {into ? "from your bank into" : "out of investments through"} {n}
      {into && Math.abs(t.at_cost) >= SHOWN ? <> ({inr(t.at_cost)} still waiting to be priced)</> : null}.
      {" "}That's money changing place, so it doesn't change your net worth.
    </p>
  );
}

const Hint = ({ text, children }: { text: string; children: string }) =>
  <span title={text} style={{ textDecoration: "underline dotted", textUnderlineOffset: 3, cursor: "help" }}>{children}</span>;

function MoverCard({ title, rows, empty }: { title: string; rows: MoveRow[]; empty: string }) {
  return (
    <Card title={title} note="By price move on what you held yesterday">
      {rows.length ? (
        <div className="attn">{rows.map(r => (
          <div key={r.instrument.key || r.instrument.label} className="attn-item" style={{ gridTemplateColumns: "minmax(0,1fr) auto" }}>
            <span className="attn-text"><HoldingLink r={r} /><small>{r.class}{r.platform ? ` · ${r.platform}` : ""}{r.price_then && r.price_now ? ` · ${signedPctOf(r)}` : ""}</small></span>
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
  return `${p >= 0 ? "+" : "−"}${Math.abs(p * 100).toFixed(2)}%`;
};
