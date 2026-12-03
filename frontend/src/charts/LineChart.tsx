import { line, curveMonotoneX } from "d3-shape";
import { scaleLinear } from "d3-scale";
import { motion, useReducedMotion } from "motion/react";
import { useState, type PointerEvent } from "react";
import { pct } from "../lib/format";
import { Tip, uniqueTicks, useWidth } from "./common";

/** Single-series line (e.g. savings rate). Gaps where a value is undefined. Crosshair + tooltip. */
export function LineChart({ points, height = 200, format = (v: number) => pct(v, 0), color = "var(--s1)", label = "Value", selected, onSelect }: {
  points: { key: string; label: string; short: string; v: number | null }[]; height?: number; format?: (v: number) => string; color?: string; label?: string;
  selected?: string | null; onSelect?: (key: string) => void;
}) {
  const [ref, W] = useWidth<HTMLDivElement>(400);
  const reduce = useReducedMotion();
  const [hi, setHi] = useState<number | null>(null);
  const vals = points.map(p => p.v).filter((v): v is number => v != null);
  if (vals.length < 2) return <div className="empty">Needs at least two months of income data.</div>;
  const m = { l: 8, r: 44, t: 12, b: 26 }, H = height;
  const lo = Math.min(0, ...vals), hiV = Math.max(0.2, ...vals);
  const y = scaleLinear().domain([lo, hiV]).nice(4).range([H - m.b, m.t]);
  const x = scaleLinear().domain([0, Math.max(1, points.length - 1)]).range([m.l, W - m.r]);
  const d = line<{ v: number | null }>().defined(p => p.v != null).x((_, i) => x(i)).y(p => y(p.v as number)).curve(curveMonotoneX)(points) || "";
  const every = Math.max(1, Math.ceil(points.length / Math.max(3, Math.floor(W / 70))));
  const move = (e: PointerEvent<SVGRectElement>) => {
    const b = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect();
    const i = Math.max(0, Math.min(points.length - 1, Math.round(x.invert(e.clientX - b.left))));
    setHi(points[i].v == null ? null : i);
  };
  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="img" aria-label={`${label} by month`}>
        {uniqueTicks(y.ticks(4), format).map(t => (
          <g key={t}>
            <line className={t === 0 ? "base-line" : "grid-line"} x1={m.l} x2={W - m.r} y1={y(t)} y2={y(t)} />
            <text x={W - m.r + 8} y={y(t) + 4}>{format(t)}</text>
          </g>
        ))}
        {points.map((p, i) => i % every === 0 && <text key={p.key} x={x(i)} y={H - 8} textAnchor="middle">{p.short}</text>)}
        {selected && points.findIndex(p => p.key === selected) >= 0 && (
          <line x1={x(points.findIndex(p => p.key === selected))} x2={x(points.findIndex(p => p.key === selected))} y1={m.t} y2={H - m.b} stroke="var(--accent)" strokeWidth={1.5} strokeDasharray="3 3" />
        )}
        <motion.path d={d} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round"
          initial={reduce ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.9, ease: [0.22, 1, 0.36, 1] }} />
        {hi != null && points[hi].v != null && (
          <g pointerEvents="none">
            <line x1={x(hi)} x2={x(hi)} y1={m.t} y2={H - m.b} stroke="var(--ink-2)" />
            <circle cx={x(hi)} cy={y(points[hi].v!)} r={4.5} fill={color} stroke="var(--surface)" strokeWidth={2} />
          </g>
        )}
        <rect className="hit" x={m.l} y={m.t} width={Math.max(0, W - m.l - m.r)} height={H - m.t - m.b} fill="transparent"
          onPointerMove={move} onPointerDown={move} onPointerLeave={() => setHi(null)}
          onClick={() => hi != null && onSelect?.(points[hi].key)} style={{ cursor: onSelect ? "pointer" : "crosshair" }} />
      </svg>
      {hi != null && points[hi].v != null && <Tip x={x(hi)} y={6} width={W} title={points[hi].label} rows={[{ label, value: format(points[hi].v!), color }]} />}
    </div>
  );
}
