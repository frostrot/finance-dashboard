import { area, curveMonotoneX, line } from "d3-shape";
import { scaleLinear, scaleTime } from "d3-scale";
import { motion, useReducedMotion } from "motion/react";
import { useId, useMemo, useState, type KeyboardEvent, type PointerEvent } from "react";
import type { HistoryPoint } from "../api/types";
import { classColor } from "../lib/colors";
import { dateLong, inr } from "../lib/format";
import { moneyMax, Tip, uniqueTicks, useWidth, type TipRow } from "./common";

/** Net worth over time: investments stacked by asset class, with the capital-invested line.
 *  Hover = crosshair readout of every class; click a band = drill into that class. */
export function AreaStack({ rows, keys, height = 320, focus, onPick }: {
  rows: HistoryPoint[]; keys: string[]; height?: number; focus?: string | null; onPick?: (key: string, date: string) => void;
}) {
  const [ref, W] = useWidth<HTMLDivElement>();
  const reduce = useReducedMotion();
  const clip = useId().replace(/:/g, "");
  const [hi, setHi] = useState<{ i: number; key: string | null; y: number } | null>(null);
  const m = { l: 8, r: 64, t: 16, b: 28 };
  const H = height;
  const n = rows.length;

  const geo = useMemo(() => {
    if (n < 2) return null;
    const dates = rows.map(r => new Date(r.date + "T00:00:00"));
    const stacks = keys.map(() => [] as [number, number][]);
    rows.forEach((r, i) => { let base = 0; keys.forEach((k, j) => { const v = Math.max(0, r.classes[k] || 0); stacks[j][i] = [base, base + v]; base += v; }); });
    const tot = rows.map((_, i) => (keys.length ? stacks[keys.length - 1][i][1] : 0));
    const max = moneyMax(Math.max(0, ...tot, ...rows.map(r => r.invested || 0)) * 1.06);
    const x = scaleTime().domain([dates[0], dates[n - 1]]).range([m.l, W - m.r]);
    const y = scaleLinear().domain([0, max]).nice(4).range([H - m.b, m.t]);
    const ar = area<[number, number]>().x((_, i) => x(dates[i])).y0(d => y(d[0])).y1(d => y(d[1])).curve(curveMonotoneX);
    const ln = line<HistoryPoint>().x((_, i) => x(dates[i])).y(r => y(r.invested || 0)).curve(curveMonotoneX);
    return { dates, stacks, tot, x, y, paths: stacks.map(s => ar(s) || ""), inv: ln(rows) || "" };
  }, [rows, keys, W, H, n]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!geo) return <div className="empty">Not enough history yet.</div>;
  const { dates, stacks, tot, x, y } = geo;
  const ticks = uniqueTicks(y.ticks(4), t => inr(t, 1));
  const xt = x.ticks(W < 520 ? 4 : 7);
  const spanDays = (dates[n - 1].getTime() - dates[0].getTime()) / 864e5;
  const fmtX = (d: Date) => spanDays > 730 ? String(d.getFullYear()) : d.toLocaleDateString("en-IN", { month: "short", year: "2-digit" });

  const nearest = (px: number) => {
    const t = x.invert(px).getTime();
    let lo = 0, hi2 = n - 1;
    while (hi2 - lo > 1) { const mid = (lo + hi2) >> 1; if (dates[mid].getTime() < t) lo = mid; else hi2 = mid; }
    return Math.abs(dates[lo].getTime() - t) < Math.abs(dates[hi2].getTime() - t) ? lo : hi2;
  };
  const bandAt = (i: number, py: number) => {
    const v = y.invert(py);
    for (let j = 0; j < keys.length; j++) if (v >= stacks[j][i][0] && v <= stacks[j][i][1]) return keys[j];
    return null;
  };
  const move = (e: PointerEvent<SVGRectElement>) => {
    const b = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect();
    const px = e.clientX - b.left, py = e.clientY - b.top;
    const i = nearest(px);
    setHi({ i, key: bandAt(i, py), y: py });
  };
  const keyNav = (e: KeyboardEvent) => {
    const cur = hi?.i ?? n - 1;
    if (e.key === "ArrowLeft") setHi({ i: Math.max(0, cur - 1), key: null, y: m.t });
    else if (e.key === "ArrowRight") setHi({ i: Math.min(n - 1, cur + 1), key: null, y: m.t });
    else if (e.key === "Home") setHi({ i: 0, key: null, y: m.t });
    else if (e.key === "End") setHi({ i: n - 1, key: null, y: m.t });
    else return;
    e.preventDefault();
  };
  const r = hi ? rows[hi.i] : null;
  const tipRows: TipRow[] = r ? [
    { label: "Investments", value: inr(tot[hi!.i]), total: true },
    ...[...keys].reverse().filter(k => r.classes[k]).map(k => ({ label: k, value: inr(r.classes[k]), color: classColor(k) })),
    { label: "Capital invested", value: inr(r.invested), color: "var(--ink)" },
  ] : [];
  const last = n - 1;
  const lit = (k: string) => (hi?.key ?? focus) ? (hi?.key ?? focus) === k : true;

  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="img" aria-label={`Net worth over time, ${dateLong(rows[0].date)} to ${dateLong(rows[last].date)}, latest ${inr(tot[last])}`}>
        <defs><clipPath id={clip}><motion.rect x={0} y={0} height={H} initial={{ width: reduce ? W : 0 }} animate={{ width: W }} transition={{ duration: reduce ? 0 : 0.9, ease: [0.22, 1, 0.36, 1] }} /></clipPath></defs>
        {ticks.map(t => (
          <g key={t}>
            <line className={t === 0 ? "base-line" : "grid-line"} x1={m.l} x2={W - m.r} y1={y(t)} y2={y(t)} />
            {t > 0 && <text x={W - m.r + 8} y={y(t) + 4}>{inr(t, 1)}</text>}
          </g>
        ))}
        {xt.map(d => <text key={+d} x={x(d)} y={H - 8} textAnchor="middle">{fmtX(d)}</text>)}
        <g clipPath={`url(#${clip})`}>
          {keys.map((k, j) => (
            <path key={k} d={geo.paths[j]} fill={classColor(k)} fillOpacity={lit(k) ? 0.88 : 0.22} stroke="var(--surface)" strokeWidth={1}
              style={{ transition: "fill-opacity 180ms" }} />
          ))}
          <path d={geo.inv} fill="none" stroke="var(--surface)" strokeWidth={4} strokeLinejoin="round" />
          <path d={geo.inv} fill="none" stroke="var(--ink)" strokeWidth={1.75} strokeDasharray="5 4" strokeLinejoin="round" />
        </g>
        <text x={W - m.r + 8} y={y(tot[last]) + 4} style={{ fill: "var(--ink)", fontWeight: 600, fontSize: 12 }}>{inr(tot[last])}</text>
        {/* direct labels (11 classes exceed what colour alone separates): name each band tall enough to hold it */}
        <g pointerEvents="none">
          {keys.map((k, j) => {
            const [lo, hi2] = stacks[j][last], top = y(hi2), bottom = y(lo);
            if (bottom - top < 14 || W < 420) return null;
            return <text key={k} className="band-label" x={x(dates[last]) - 8} y={(top + bottom) / 2 + 4} textAnchor="end">{k}</text>;
          })}
        </g>
        <circle cx={x(dates[last])} cy={y(tot[last])} r={4} fill="var(--ink)" stroke="var(--surface)" strokeWidth={2} />
        {hi && (
          <g pointerEvents="none">
            <line x1={x(dates[hi.i])} x2={x(dates[hi.i])} y1={m.t} y2={H - m.b} stroke="var(--ink-2)" strokeWidth={1} />
            <circle cx={x(dates[hi.i])} cy={y(tot[hi.i])} r={4.5} fill="var(--ink)" stroke="var(--surface)" strokeWidth={2} />
          </g>
        )}
        <rect className="hit" x={m.l} y={m.t} width={Math.max(0, W - m.l - m.r)} height={H - m.t - m.b} fill="transparent" tabIndex={0}
          aria-label="Chart: use left and right arrow keys to read values"
          onPointerMove={move} onPointerDown={move} onPointerLeave={() => setHi(null)} onFocus={() => setHi(h => h ?? { i: last, key: null, y: m.t })} onBlur={() => setHi(null)}
          onKeyDown={keyNav} onClick={() => { if (hi?.key && onPick) onPick(hi.key, rows[hi.i].date); }}
          style={{ cursor: hi?.key && onPick ? "pointer" : "crosshair" }} />
      </svg>
      {hi && r && <Tip x={x(dates[hi.i])} y={8} width={W} title={dateLong(r.date)} rows={tipRows}
        hint={onPick ? (hi.key ? <>Click to open <b>{hi.key}</b></> : "Point at a band to drill in") : undefined} />}
    </div>
  );
}
