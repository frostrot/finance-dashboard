import { useMemo, useState } from "react";
import { useBenchmark, useHolding, useInvestments, useNetworth, useSips, useTax } from "../api/client";
import { useData, type Snapshot } from "../api/DataContext";
import type { ReturnRow, TradeRow } from "../api/types";
import { field, fromNetworth, num, str } from "../api/types";
import { Sparkline } from "../charts/Sparkline";
import { Treemap, type TreemapItem } from "../charts/Treemap";
import { BarList } from "../components/BarList";
import { ClosedToggle } from "../components/Closed";
import { Drawer } from "../components/Drawer";
import { Icon } from "../components/icons";
import { Table, type Col } from "../components/Table";
import { TreeTable } from "../components/TreeTable";
import { Card, ChartCard, Delta, Page, Pill, Section, Segmented } from "../components/ui";
import { classColor, classRank } from "../lib/colors";
import { dateLong, full, inr, num as fnum, pct, signed, tone } from "../lib/format";
import { useQuery } from "../lib/url";

const UNITLESS = new Set(["PPF", "EPF", "NPS"]);
const cls = (r: ReturnRow) => str(r, "class") || "Other";
const platformOf = (r: ReturnRow) => field<{ key: string | null; label: string | null }>(r, "platform");
/** null when the platform is unknown (API: {key:"unknown", label:"Unknown"}); never a guess */
const platformName = (p: { key: string | null; label: string | null } | null | undefined) => (!p || p.key === "unknown" || !p.label ? null : p.label);
const Platform = ({ p }: { p: { key: string | null; label: string | null } | null | undefined }) => platformName(p) ? <Pill>{platformName(p)}</Pill> : <span className="unknown">Unknown</span>;


export default function Investments() {
  const { data } = useData();
  const d = data as Snapshot;
  const [q, setQ] = useQuery();
  const [showClosed, setShowClosed] = useState(false);       // closed platforms and sold-out funds (include_closed)
  const inst = useInvestments("instrument", showClosed), classes = useInvestments("class", showClosed), plats = useInvestments("platform", showClosed);
  const nw = useNetworth(showClosed);
  const toggleClosed = () => setShowClosed(v => !v);
  const cl = q.class || null, platform = q.platform || null;
  const [group, setGroup] = useState<"class" | "platform">("class");
  const all = inst.data?.rows || [];
  const rows = useMemo(() => all.filter(h => (!cl || cls(h) === cl) && (!platform || platformOf(h)?.key === platform)), [all, cl, platform]);
  const total = inst.data ? Number(inst.data.total.value) || rows.reduce((a, h) => a + h.value, 0) : 0;
  const scopeValue = rows.reduce((a, h) => a + h.value, 0), scopeInvested = rows.reduce((a, h) => a + (h.invested || 0), 0);
  const scopeDay = rows.reduce((a, h) => a + (num(h, "day_change") || 0), 0);
  const clsRow = cl ? classes.data?.rows.find(c => c.key === cl) : null, platRow = platform ? plats.data?.rows.find(p => p.key === platform) : null;
  const scopeXirr = clsRow ? clsRow.xirr : platRow ? platRow.xirr : !cl && !platform ? (inst.data?.total.xirr as number | null | undefined) ?? null : null;
  const platformLabel = platform ? (platRow?.label || platform) : null;
  const title = cl || platformLabel || "Investments";
  const crumbs = cl || platform ? [{ label: "Overview", to: "/" }, { label: "Investments", to: "/investments" }, { label: title }] : [{ label: "Overview", to: "/" }, { label: "Investments" }];
  const open = (key: string) => setQ({ holding: key });
  const items: TreemapItem[] = rows.filter(h => h.value >= 1).map(h => ({ key: h.key, label: h.label, value: h.value, cls: cls(h), platform: platformName(platformOf(h)) || "Unknown", gain: h.gain ?? null, gain_pct: h.gain_pct ?? null, xirr: h.xirr ?? null }));
  const classList = [...new Set(all.map(cls))].sort((a, b) => classRank(a) - classRank(b));
  const tree = useMemo(() => {
    if (!nw.data) return null;
    const root = fromNetworth(nw.data);       // closed nodes are left out by the API unless include_closed
    return { ...root, label: "Net worth", children: root.children.filter(c => !c.liability) };
  }, [nw.data]);

  return (
    <Page crumbs={crumbs} eyebrow={cl ? "Asset class" : platform ? "Platform" : "Portfolio"} title={title}
      lede={cl || platform ? `${rows.length} holding${rows.length === 1 ? "" : "s"} · ${pct(total ? scopeValue / total : null)} of investments` : "Everything you own, valued at the latest prices. Click any tile or row for its lots, trades and price history."}>
      {inst.error && <div className="banner"><Icon name="alert" /> {inst.error}</div>}
      <div className="hero" style={{ paddingTop: 0 }}>
        <div className="hero-number" style={{ fontSize: "clamp(40px, 7vw, 76px)", marginTop: 0 }}>{inst.data ? inr(scopeValue) : "—"}</div>
        <div className="hero-sub">
          <span>Invested <b>{inr(scopeInvested)}</b></span>
          <span>Gain <b className={tone(scopeValue - scopeInvested)}>{signed(scopeValue - scopeInvested)}</b> ({pct(scopeInvested ? (scopeValue - scopeInvested) / scopeInvested : null)})</span>
          {scopeXirr != null && <span>XIRR <b>{pct(scopeXirr)}</b></span>}
          <Delta value={scopeDay}>{signed(scopeDay)} today</Delta>
        </div>
        {(cl || platform) && (
          <div className="active-filters" style={{ marginTop: 18 }}>
            <span className="faint" style={{ fontSize: 13 }}>Filtered by</span>
            {cl && <button className="chip filter" onClick={() => setQ({ class: null })} aria-label={`Remove filter ${cl}`}><span className="sw" style={{ background: classColor(cl) }} />{cl} <span className="x">×</span></button>}
            {platform && <button className="chip filter" onClick={() => setQ({ platform: null })} aria-label={`Remove filter ${platformLabel}`}>{platformLabel} <span className="x">×</span></button>}
          </div>
        )}
      </div>

      <Section title="Portfolio map" note="Each tile is a holding, sized by current value and coloured by asset class."
        actions={!cl && !platform ? <Segmented label="Group by" value={group} onChange={setGroup} options={[{ value: "class", label: "Asset class" }, { value: "platform", label: "Platform" }]} /> : undefined}>
        <ChartCard title={group === "class" || cl ? "By asset class" : "By platform"} note="Hover for gain and XIRR; click to open."
          legend={<div className="legend">{classList.filter(k => rows.some(h => cls(h) === k)).map(k => (
            <button key={k} aria-pressed={cl === k} onClick={() => setQ({ class: cl === k ? null : k })}><i style={{ background: classColor(k) }} />{k}</button>))}</div>}
          chart={inst.data ? <Treemap holdings={items} groupBy={h => (group === "platform" && !cl ? h.platform : h.cls)} onPick={h => open(h.key)} /> : <div className="empty" style={{ height: 380 }}>Loading…</div>}
          table={<HoldingsTable rows={rows} total={total} onRow={h => open(h.key)} />} />
      </Section>

      {!cl && !platform && (
        <Section title="Net worth tree" note="Asset class → platform → holding. Expand a row; a holding opens its lots, trades and price history. XIRR at every level uses every flow under it.">
          <Card><TreeTable root={tree} loading={nw.loading} error={nw.error} param="tree" compareLabel="Gain" deltaGood="up" valueLabel="Value" onInstrument={open} />
            <ClosedToggle hidden={nw.data?.hidden_closed} show={showClosed} toggle={toggleClosed} noun="closed platforms and positions" /></Card>
        </Section>
      )}

      {!cl && !platform && (
        <Section title="Asset classes" note="XIRR uses every dated cash flow, so it is the true annualised return. Click a class to focus on it.">
          <Card><div className="table-wrap"><ClassTable rows={classes.data?.rows || []} onRow={c => setQ({ class: c.key })} /></div>
            <ClosedToggle hidden={classes.data?.hidden_closed} show={showClosed} toggle={toggleClosed} noun="classes with nothing held" /></Card>
        </Section>
      )}

      {!cl && !platform && <AgainstIndex />}

      {!cl && !platform && <MonthlySips onOpen={open} />}

      <HoldingsSection rows={rows} closed={{ hidden: inst.data?.hidden_closed ?? 0, show: showClosed, toggle: toggleClosed }} all={all} classList={classList} total={total} cl={cl} onClass={c => setQ({ class: c })} onOpen={open} />

      <Section title="Platforms, gains and tax" id="tax">
        <div className="grid g-3">
          <Card title="By platform" note="Current value held per app. Click to filter.">
            <BarList items={(plats.data?.rows || []).map(x => ({ key: x.key, label: x.key === "unknown" ? "Unknown" : x.label, value: x.value }))} selected={platform} onSelect={k => setQ({ platform: platform === k ? null : k })} />
            <ClosedToggle hidden={plats.data?.hidden_closed} show={showClosed} toggle={toggleClosed} noun="closed platforms" />
          </Card>
          <Gains />
          <TaxCard d={d} />
        </div>
      </Section>

      <HoldingDrawer instrument={q.holding || null} row={all.find(h => h.key === q.holding) || null} total={total} onClose={() => setQ({ holding: null }, { replace: true })} />
    </Page>
  );
}

function ClassTable({ rows, onRow }: { rows: ReturnRow[]; onRow: (c: ReturnRow) => void }) {
  return (
    <Table rows={rows} onRow={onRow} label="Asset classes" rowKey={r => r.key} empty="Loading…" cols={[
      { key: "label", label: "Class", render: r => <span className="cell-asset"><span className="sw" style={{ background: classColor(r.label) }} /><span className="name">{r.label}</span></span> },
      { key: "invested", label: "Invested", num: true, render: r => full(r.invested) },
      { key: "value", label: "Current", num: true, render: r => full(r.value) },
      { key: "gain", label: "Gain", num: true, render: r => <span className={tone(r.gain)}>{signed(r.gain, full)}</span> },
      { key: "gain_pct", label: "Abs. return", num: true, render: r => <span className={tone(r.gain_pct)}>{pct(r.gain_pct)}</span> },
      { key: "xirr", label: "XIRR", num: true, render: r => <span className={tone(r.xirr)} title={r.xirr_reliable === false ? "less than a year of history: not annualised reliably" : undefined}>{pct(r.xirr)}{r.xirr_reliable === false ? "*" : ""}</span> },
      { key: "day_change", label: "Today", num: true, sortValue: r => num(r, "day_change"), render: r => <span className={tone(num(r, "day_change"))}>{signed(num(r, "day_change"))}</span> },
      { key: "share", label: "Share", num: true, render: r => pct(r.share) },
    ]} />
  );
}

function holdingCols(total: number): Col<ReturnRow>[] {
  return [
    { key: "label", label: "Holding", render: r => <span className="cell-asset"><span className="sw" style={{ background: classColor(cls(r)) }} /><span className="name">{r.label}</span>{field(r, "stale") === true && <Pill kind="warn">stale price</Pill>}</span> },
    { key: "platform", label: "Platform", sortValue: r => platformName(platformOf(r)) ?? "~", render: r => <Platform p={platformOf(r)} /> },
    { key: "units", label: "Units", num: true, extra: true, sortValue: r => num(r, "units"), render: r => UNITLESS.has(cls(r)) ? "—" : fnum(num(r, "units"), 3) },
    { key: "avg_cost", label: "Avg cost", num: true, extra: true, sortValue: r => num(r, "avg_cost"), render: r => UNITLESS.has(cls(r)) ? "—" : fnum(num(r, "avg_cost")) },
    { key: "price", label: "Price", num: true, extra: true, sortValue: r => num(r, "price"), render: r => fnum(num(r, "price")) },
    { key: "invested", label: "Invested", num: true, render: r => full(r.invested) },
    { key: "value", label: "Value", num: true, render: r => full(r.value) },
    { key: "gain", label: "Gain", num: true, render: r => <span className={tone(r.gain)}>{signed(r.gain, full)}</span> },
    { key: "gain_pct", label: "%", num: true, render: r => <span className={tone(r.gain_pct)}>{pct(r.gain_pct)}</span> },
    { key: "xirr", label: "XIRR", num: true, render: r => <span className={tone(r.xirr)} title={r.xirr_reliable === false ? "less than a year of history" : undefined}>{pct(r.xirr)}{r.xirr_reliable === false ? "*" : ""}</span> },
    { key: "day_change", label: "Today", num: true, sortValue: r => num(r, "day_change"), render: r => <span className={tone(num(r, "day_change"))}>{signed(num(r, "day_change"))}</span> },
    { key: "weight", label: "Weight", num: true, sortValue: r => r.value, render: r => pct(total ? r.value / total : null) },
    { key: "lt_gain", label: "LT / ST gain", num: true, extra: true, sortValue: r => num(r, "lt_gain"), render: r => <span className="muted">{inr(num(r, "lt_gain"))} / {inr(num(r, "st_gain"))}</span> },
  ];
}

function HoldingsTable({ rows, total, onRow, showExtra = false }: { rows: ReturnRow[]; total: number; onRow: (h: ReturnRow) => void; showExtra?: boolean }) {
  return <Table rows={rows} cols={holdingCols(total)} sortable sort="value" onRow={onRow} showExtra={showExtra} label="Holdings" rowKey={r => r.key} empty="Loading…" />;
}

function HoldingsSection({ rows, closed, all, classList, total, cl, onClass, onOpen }: { rows: ReturnRow[]; closed: { hidden: number; show: boolean; toggle: () => void }; all: ReturnRow[]; classList: string[]; total: number; cl: string | null; onClass: (c: string | null) => void; onOpen: (k: string) => void }) {
  const [more, setMore] = useState(false);
  return (
    <Section title="Holdings" note="FIFO cost basis. Click a column to sort, a row to see its lots and trades. * = under a year of history.">
      <Card actions={<div className="chips" role="group" aria-label="Filter by asset class">
        <button className="chip" aria-pressed={!cl} onClick={() => onClass(null)}>All</button>
        {classList.filter(k => all.some(h => cls(h) === k)).map(k => <button key={k} className="chip" aria-pressed={cl === k} onClick={() => onClass(cl === k ? null : k)}><span className="sw" style={{ background: classColor(k) }} />{k}</button>)}
      </div>} title={`${rows.length} holding${rows.length === 1 ? "" : "s"}`}>
        <div className="table-wrap"><HoldingsTable rows={rows} total={total} onRow={h => onOpen(h.key)} showExtra={more} /></div>
        <div className="card-foot"><button className="link" onClick={() => setMore(v => !v)} aria-pressed={more}>{more ? "Fewer columns" : "More columns: units, average cost, price, LT/ST gains"}</button>
          <ClosedToggle hidden={closed.hidden} show={closed.show} toggle={closed.toggle} noun="sold-out holdings" /></div>
      </Card>
    </Section>
  );
}

function Gains() {
  const t = useTax();
  const realized = (t.data?.realized || []).map(r => ({ fy: String(field(r, "fy") ?? ""), st: num(r, "st") || 0, lt: num(r, "lt") || 0, proceeds: num(r, "proceeds") || 0 })).reverse();
  return (
    <Card title="Capital gains" note="Realised, by financial year (FIFO)">
      <Table rows={realized} empty={t.loading ? "Loading…" : "No sales yet."} label="Realised gains by financial year" cols={[
        { key: "fy", label: "FY" },
        { key: "st", label: "Short-term", num: true, render: r => <span className={tone(r.st)}>{signed(r.st)}</span> },
        { key: "lt", label: "Long-term", num: true, render: r => <span className={tone(r.lt)}>{signed(r.lt)}</span> },
        { key: "proceeds", label: "Sold", num: true, render: r => inr(r.proceeds) },
      ]} />
    </Card>
  );
}

/** Your return per class beside the same money, on the same dates, in one index fund. */
function AgainstIndex() {
  const b = useBenchmark().data;
  const own = b?.rows ?? [];
  if (!b?.available || !b.total || !own.length) return null;
  const rows = own.length > 1 ? [...own, b.total] : own;
  const gap = (r: (typeof rows)[number]) => (r.benchmark_value == null ? null : r.value - r.benchmark_value);
  return (
    <Section title="Against the index" note={<>What the same money, on the same dates, would be worth in a {b.name}. Its real NAVs are used, so dividends and costs are included.</>}>
      <Card><div className="table-wrap"><Table rows={rows} label="Returns against an index fund" rowKey={r => r.class} cols={[
        { key: "class", label: "Class", render: r => r === b.total ? <b>{r.class}</b> : <span className="cell-asset"><span className="sw" style={{ background: classColor(r.class) }} /><span className="name">{r.class}</span></span> },
        { key: "value", label: "You have", num: true, render: r => full(r.value) },
        { key: "benchmark_value", label: "Index fund", num: true, render: r => full(r.benchmark_value) },
        { key: "gap", label: "Difference", num: true, render: r => <span className={tone(gap(r))}>{signed(gap(r), full)}</span> },
        { key: "xirr", label: "Your XIRR", num: true, render: r => <span className={tone(r.xirr)}>{pct(r.xirr, 1)}</span> },
        { key: "benchmark_xirr", label: "Index XIRR", num: true, render: r => <span className="muted">{pct(r.benchmark_xirr, 1)}</span> },
      ]} /></div></Card>
    </Section>
  );
}

/** Each running SIP: what it adds, how steady it has been, and whether it grew. */
function MonthlySips({ onOpen }: { onOpen: (key: string) => void }) {
  const d = useSips().data;
  const [ended, setEnded] = useState(false);
  if (!d?.rows.length) return null;
  const stopped = d.rows.filter(r => r.status === "stopped");
  const rows = ended ? d.rows : d.rows.filter(r => r.status !== "stopped");
  return (
    <Section title="Monthly SIPs" note={<><b>{full(d.monthly_commitment)}</b> a month across {d.active} running SIP{d.active === 1 ? "" : "s"}. Step-up compares today’s instalment with a year ago.</>}>
      <Card><div className="table-wrap"><Table rows={rows} label="Monthly SIPs" rowKey={r => r.key} onRow={r => onOpen(r.key)} empty="No SIP is running." cols={[
        { key: "label", label: "SIP", render: r => <span className="cell-asset"><span className="sw" style={{ background: classColor(r.class ?? "") }} /><span className="name">{r.label}</span>{r.status !== "active" && <Pill kind="warn">{r.status}</Pill>}</span> },
        { key: "monthly_amount", label: "Each month", num: true, render: r => full(r.monthly_amount) },
        { key: "months", label: "Months paid", num: true, render: r => <span title={r.missed_months_12m.length ? `No instalment in ${r.missed_months_12m.join(", ")}` : "No month missed"}>{r.months_expected_12m ? `${r.months_hit_12m} of ${r.months_expected_12m}` : "—"}</span> },
        { key: "step_up", label: "Step-up", num: true, render: r => (r.step_up == null ? "—" : <span className={tone(r.step_up)}>{pct(r.step_up, 0)}</span>) },
        { key: "last", label: "Last", num: true, render: r => <span className="muted">{dateLong(r.last)}</span> },
        { key: "total", label: "Put in so far", num: true, render: r => inr(r.total) },
      ]} /></div>
        <ClosedToggle hidden={stopped.length} show={ended} toggle={() => setEnded(v => !v)} noun="stopped" /></Card>
    </Section>
  );
}

function TaxCard({ d: _d }: { d: Snapshot }) {
  const t = useTax();
  const x = t.data;
  const row = (label: string, v: number | null | undefined) => <div style={{ display: "flex", justifyContent: "space-between" }}><span>{label}</span><b>{inr(v)}</b></div>;
  return (
    <Card title="Tax if sold today" note="Estimate with 4% cess, after setting off losses. Equity: 12.5% long-term above ₹1.25L a person, 20% short-term. Crypto 30%, no set-off.">
      <div className="stat-value" style={{ fontSize: 34, marginBottom: 14 }}>{x ? inr(x.tax_if_sold_today) : "—"}</div>
      {x && <div className="kv" style={{ gridTemplateColumns: "1fr", gap: 10, marginBottom: 0 }}>
        {row("Long-term gains", x.unrealised.lt)}{row("Short-term gains", x.unrealised.st)}
        {x.by_investor.map(p => <div key={p.investor ?? "me"} style={{ display: "contents" }}>
          {x.by_investor.length > 1 && row(`Tax · ${p.investor ?? "you"}`, p.tax)}
          {row(`Tax-free gains left ${x.fy}${x.by_investor.length > 1 ? ` · ${p.investor ?? "you"}` : ""}`, p.exemption_left)}
        </div>)}
        {row("Can be booked tax-free now", x.harvestable_ltcg)}
      </div>}
      {x && x.harvest_candidates.length > 0 && <div className="stat-note" style={{ marginTop: 12 }}>Harvest candidates: {x.harvest_candidates.slice(0, 3).map(c => `${str(c, "label")} (${inr(num(c, "lt_gain"))})`).join(", ")}</div>}
    </Card>
  );
}

function HoldingDrawer({ instrument, row, total, onClose }: { instrument: string | null; row: ReturnRow | null; total: number; onClose: () => void }) {
  const h = useHolding(instrument);
  const x = h.data;
  const hr = x?.holding || row || null;
  const c = x?.class || (row ? cls(row) : null);
  const unitless = c ? UNITLESS.has(c) : false;
  const value = num(hr, "value"), gain = num(hr, "gain");
  return (
    <Drawer open={!!instrument} onClose={onClose} title={x?.label || row?.label || instrument || ""}
      eyebrow={c ? <><span className="sw" style={{ background: classColor(c), marginRight: 6, verticalAlign: "-1px" }} />{c} · {platformName(field(hr, "platform")) ?? "Unknown platform"}</> : null}>
      {!x && !row ? <div className="empty">{h.error || "Loading…"}</div> : (
        <>
          <div className="hero-number" style={{ fontSize: 44, margin: "0 0 6px" }}>{inr(value)}</div>
          <div className="hero-sub" style={{ marginBottom: 24 }}>
            <span className={tone(gain)}><b>{signed(gain)}</b> ({pct(num(hr, "gain_pct"))})</span>
            <span>XIRR <b>{pct(num(hr, "xirr"))}</b>{field(hr, "xirr_reliable") === false ? " (under a year)" : ""}</span>
            <Delta value={num(hr, "day_change")}>{signed(num(hr, "day_change"))} today</Delta>
          </div>
          {field(hr, "stale") === true && <div className="banner"><Icon name="alert" /> Price is out of date ({str(hr, "price_date")}). Check the price feed mapping in config.json.</div>}
          <div className="kv">
            <div><span>Invested</span><b>{full(num(hr, "invested"))}</b></div>
            <div><span>Weight</span><b>{pct(total && value != null ? value / total : null)}</b></div>
            {!unitless && <><div><span>Units</span><b>{fnum(num(hr, "units"), 3)}</b></div><div><span>Average cost</span><b>{fnum(num(hr, "avg_cost"))}</b></div></>}
            <div><span>Price</span><b>{fnum(num(hr, "price"))}</b></div>
            <div><span>Price date</span><b>{str(hr, "price_date") ? dateLong(str(hr, "price_date")!) : "—"}</b></div>
            <div><span>Long-term gain</span><b className={tone(num(hr, "lt_gain"))}>{inr(num(hr, "lt_gain"))}</b></div>
            <div><span>Short-term gain</span><b className={tone(num(hr, "st_gain"))}>{inr(num(hr, "st_gain"))}</b></div>
            <div><span>Held for</span><b>{(() => { const dd = num(hr, "held_days"); return dd == null ? "—" : dd > 400 ? `${(dd / 365).toFixed(1)} years` : `${dd} days`; })()}</b></div>
            <div><span>Long-term after</span><b>{x?.long_term_after_days ? `${x.long_term_after_days} days` : "—"}</b></div>
          </div>
          {Array.isArray(field(hr, "positions")) && <>
            <div className="subhead">By account</div>
            <div className="table-wrap"><Table rows={field(hr, "positions") as Record<string, unknown>[]} label="By account" cols={[
              { key: "platform", label: "Account", render: r => String(r.platform ?? "Unknown") },
              { key: "units", label: "Units", num: true, render: r => fnum(num(r, "units"), 3) },
              { key: "invested", label: "Invested", num: true, render: r => full(num(r, "invested")) },
              { key: "value", label: "Value", num: true, render: r => full(num(r, "value")) },
              { key: "gain", label: "Gain", num: true, render: r => <span className={tone(num(r, "gain"))}>{signed(num(r, "gain"), full)}</span> },
            ]} /></div>
          </>}
          {!unitless && <>
            <div className="subhead">Price, last 3 years</div>
            {x ? <Sparkline data={x.prices} refValue={num(hr, "avg_cost")} /> : <div className="empty">Loading…</div>}
          </>}
          {x && x.lots.length > 0 && <>
            <div className="subhead">Open lots (FIFO) · {x.lots.length}</div>
            <div className="table-wrap"><Table rows={x.lots} label="Open lots" cols={[
              { key: "date", label: "Bought", render: r => dateLong(r.date) },
              ...(x.lots.some(l => l.platform) ? [{ key: "platform", label: "Account", render: (r: typeof x.lots[number]) => r.platform ?? "—" }] : []),
              { key: "units", label: "Units", num: true, render: r => unitless ? "—" : fnum(r.units, 3) },
              { key: "cost", label: "Cost", num: true, render: r => full(r.cost) },
              { key: "value", label: "Value", num: true, render: r => full(r.value) },
              { key: "gain", label: "Gain", num: true, render: r => <span className={tone(r.gain)}>{signed(r.gain, full)}</span> },
              { key: "term", label: "Term", render: r => r.term ? <Pill kind={r.term === "long" ? "ok" : undefined}>{r.term}{r.days_to_long_term ? ` · LT in ${r.days_to_long_term}d` : ""}</Pill> : "—" },
            ]} /></div>
          </>}
          {x && x.realized.length > 0 && <>
            <div className="subhead">Sold lots</div>
            <div className="table-wrap"><Table rows={x.realized} label="Realised lots" cols={[
              { key: "sell_date", label: "Sold", render: r => dateLong(r.sell_date) },
              { key: "buy_date", label: "Bought", render: r => dateLong(r.buy_date) },
              { key: "proceeds", label: "Proceeds", num: true, render: r => full(r.proceeds) },
              { key: "gain", label: "Gain", num: true, render: r => <span className={tone(r.gain)}>{signed(r.gain, full)}</span> },
              { key: "term", label: "Term", render: r => <Pill>{r.term}</Pill> },
            ]} /></div>
          </>}
          <div className="subhead">Trades{x ? ` (${x.trades.length})` : ""}</div>
          {x ? <div className="table-wrap"><Table<TradeRow> rows={x.trades} empty="No trades recorded." label="Trades" rowKey={r => String(r.id)} cols={[
            { key: "date", label: "Date", render: r => dateLong(r.date) },
            { key: "type", label: "Type", render: r => <Pill kind={r.type === "Sell" ? "warn" : undefined}>{r.type}{r.estimated ? " (est.)" : ""}</Pill> },
            { key: "units", label: "Units", num: true, render: r => unitless ? "—" : fnum(r.units, 3) },
            { key: "amount", label: "Amount", num: true, render: r => full(r.amount) },
            { key: "origin", label: "Source", render: r => <span className="faint">{r.origin}</span> },
          ]} /></div> : <div className="empty">{h.error || "Loading…"}</div>}
        </>
      )}
    </Drawer>
  );
}
