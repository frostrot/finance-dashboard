import { area, curveMonotoneX, line } from "d3-shape";
import { scaleLinear } from "d3-scale";
import { motion, useReducedMotion } from "motion/react";
import { useState, type PointerEvent } from "react";
import { inr } from "../lib/format";
import { moneyMax, Tip, uniqueTicks, useWidth } from "./common";

export interface ProjPoint { year: number; corpus: number; target: number }

/** Projected corpus vs the FI target, one axis (both in the same rupees). The crossing year is marked. */
export function ProjectionChart({ points, fiYear, fiAt, height = 300, unitLabel }: { points: ProjPoint[]; fiYear: number | null; /** exact position on the year axis (first point = now) */ fiAt?: number | null; height?: number; unitLabel: string }) {
  const [ref, W] = useWidth<HTMLDivElement>();
  const reduce = useReducedMotion();
  const [hi, setHi] = useState<number | null>(null);
  if (points.length < 2) return <div className="empty">Not enough data to project.</div>;
  const m = { l: 8, r: 64, t: 16, b: 28 }, H = height;
  const x = scaleLinear().domain([points[0].year, points[points.length - 1].year]).range([m.l, W - m.r]);
  const y = scaleLinear().domain([0, moneyMax(Math.max(0, ...points.map(p => Math.max(p.corpus, p.target))) * 1.05)]).nice(4).range([H - m.b, m.t]);
  const corpusLine = line<ProjPoint>().x(p => x(p.year)).y(p => y(p.corpus)).curve(curveMonotoneX)(points) || "";
  const corpusArea = area<ProjPoint>().x(p => x(p.year)).y0(H - m.b).y1(p => y(p.corpus)).curve(curveMonotoneX)(points) || "";
  const targetLine = line<ProjPoint>().x(p => x(p.year)).y(p => y(p.target)).curve(curveMonotoneX)(points) || "";
  const every = Math.max(1, Math.ceil(points.length / Math.max(4, Math.floor(W / 70))));
  const move = (e: PointerEvent<SVGRectElement>) => {
    const b = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect();
    const yr = x.invert(e.clientX - b.left);
    let best = 0; points.forEach((p, i) => { if (Math.abs(p.year - yr) < Math.abs(points[best].year - yr)) best = i; });
    setHi(best);
  };
  const p = hi != null ? points[hi] : null;
  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="img" aria-label={`Projected investments vs the financial-independence target, ${unitLabel}${fiYear ? `; target reached in ${fiYear}` : ""}`}>
        {uniqueTicks(y.ticks(4), t => inr(t, 1)).map(t => (
          <g key={t}><line className={t === 0 ? "base-line" : "grid-line"} x1={m.l} x2={W - m.r} y1={y(t)} y2={y(t)} />{t > 0 && <text x={W - m.r + 8} y={y(t) + 4}>{inr(t, 1)}</text>}</g>
        ))}
        {points.map((pt, i) => i % every === 0 && <text key={pt.year} x={x(pt.year)} y={H - 8} textAnchor="middle">{pt.year}</text>)}
        <path d={corpusArea} fill="var(--accent)" opacity={0.12} />
        <motion.path d={corpusLine} fill="none" stroke="var(--accent)" strokeWidth={2.25} initial={reduce ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 1, ease: [0.22, 1, 0.36, 1] }} />
        <path d={targetLine} fill="none" stroke="var(--ink)" strokeWidth={1.5} strokeDasharray="6 5" />
        <text x={W - m.r + 8} y={y(points[points.length - 1].target) - 8} style={{ fill: "var(--ink)", fontWeight: 600 }}>Target</text>
        {fiYear != null && fiYear >= points[0].year && fiYear <= points[points.length - 1].year && (
          <g>
            <line x1={x(fiAt ?? fiYear)} x2={x(fiAt ?? fiYear)} y1={m.t} y2={H - m.b} stroke="var(--up)" strokeDasharray="3 3" strokeWidth={1.5} />
            <text x={x(fiAt ?? fiYear) + 6} y={m.t + 12} style={{ fill: "var(--up)", fontWeight: 600 }}>FI {fiYear}</text>
          </g>
        )}
        {p && <g pointerEvents="none"><line x1={x(p.year)} x2={x(p.year)} y1={m.t} y2={H - m.b} stroke="var(--ink-2)" /><circle cx={x(p.year)} cy={y(p.corpus)} r={4.5} fill="var(--accent)" stroke="var(--surface)" strokeWidth={2} /></g>}
        <rect x={m.l} y={m.t} width={Math.max(0, W - m.l - m.r)} height={H - m.t - m.b} fill="transparent" onPointerMove={move} onPointerDown={move} onPointerLeave={() => setHi(null)} />
      </svg>
      {p && <Tip x={x(p.year)} y={6} width={W} title={`${p.year} · ${unitLabel}`} rows={[
        { label: "Projected investments", value: inr(p.corpus), color: "var(--accent)", total: true },
        { label: "Target", value: inr(p.target), color: "var(--ink)" },
        { label: p.corpus >= p.target ? "Above target" : "Still to go", value: inr(Math.abs(p.target - p.corpus)) },
      ]} />}
    </div>
  );
}
