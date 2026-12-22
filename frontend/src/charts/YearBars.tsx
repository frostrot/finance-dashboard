import { scaleBand, scaleLinear } from "d3-scale";
import { motion, useReducedMotion } from "motion/react";
import { useState } from "react";
import { inr, signed } from "../lib/format";
import { moneyMax, Tip, uniqueTicks, useWidth } from "./common";

export interface YearBar { key: string; label: string; added: number; growth: number; partial?: boolean; pct?: string }

/** One bar per year: money added stacked with growth on top when positive; a loss hangs below the zero line. */
export function YearBars({ years, height = 260, addedColor, upColor, downColor }: {
  years: YearBar[]; height?: number; addedColor: string; upColor: string; downColor: string;
}) {
  const [ref, W] = useWidth<HTMLDivElement>();
  const reduce = useReducedMotion();
  const [hi, setHi] = useState<number | null>(null);
  const m = { l: 8, r: 56, t: 10, b: 26 };
  const H = height;
  if (!years.length) return <div className="empty">No investment history yet.</div>;
  const top = moneyMax(Math.max(0, ...years.map(y => Math.max(0, y.added) + Math.max(0, y.growth))) * 1.05);
  const bottom = Math.min(0, ...years.map(y => Math.min(0, y.added) + Math.min(0, y.growth))) * 1.05;
  const x = scaleBand().domain(years.map(y => y.key)).range([m.l, W - m.r]).paddingInner(0.32).paddingOuter(0.12);
  const y = scaleLinear().domain([bottom, top]).nice(5).range([H - m.b, m.t]);
  const bw = x.bandwidth(), step = x.step();
  // positive parts stack upward from 0, negative parts downward, in the order added -> growth
  const parts = (d: YearBar) => {
    let up = 0, down = 0;
    return [{ k: "added", v: d.added }, { k: "growth", v: d.growth }].map(p => {
      const from = p.v >= 0 ? up : down, to = from + p.v;
      if (p.v >= 0) up = to; else down = to;
      return { ...p, y0: y(Math.max(from, to)), y1: y(Math.min(from, to)) };
    });
  };
  const color = (k: string, v: number) => (k === "added" ? addedColor : v >= 0 ? upColor : downColor);
  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="img" aria-label="Money added and growth per year">
        <defs>
          <pattern id="yb-hatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="5" stroke="var(--surface)" strokeWidth="2.2" />
          </pattern>
        </defs>
        {uniqueTicks(y.ticks(5), inr).map(t => (
          <g key={t}>
            <line className={t === 0 ? "base-line" : "grid-line"} x1={m.l} x2={W - m.r} y1={y(t)} y2={y(t)} />
            <text x={W - m.r + 8} y={y(t) + 4}>{inr(t)}</text>
          </g>
        ))}
        {years.map((d, i) => {
          const gx = x(d.key)!;
          return (
            <g key={d.key}>
              {hi === i && <rect x={gx - (step - bw) / 2} y={m.t} width={step} height={H - m.t - m.b} rx={8} fill="var(--surface-2)" opacity={0.7} />}
              {parts(d).map(p => {
                const h = p.y1 - p.y0;
                if (h < 0.5) return null;
                return (
                  <g key={p.k}>
                    <motion.rect x={gx} y={p.y0} width={bw} height={h} rx={3} fill={color(p.k, p.v)} opacity={d.partial ? 0.6 : 1}
                      initial={reduce ? false : { scaleY: 0 }} animate={{ scaleY: 1 }}
                      style={{ transformOrigin: `0px ${y(0)}px`, transformBox: "view-box" }}
                      transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1], delay: Math.min(i, 24) * 0.02 }} />
                    {d.partial && <rect x={gx} y={p.y0} width={bw} height={h} rx={3} fill="url(#yb-hatch)" />}
                  </g>
                );
              })}
              <text x={gx + bw / 2} y={H - 8} textAnchor="middle">{d.label}{d.partial ? "*" : ""}</text>
            </g>
          );
        })}
        {years.map((d, i) => (
          <rect key={d.key} className="hit" x={x(d.key)! - (step - bw) / 2} y={m.t} width={step} height={H - m.t - m.b} fill="transparent"
            tabIndex={0}
            aria-label={`${d.label}: money added ${inr(d.added)}, growth ${signed(d.growth)}`}
            onPointerEnter={() => setHi(i)} onPointerLeave={() => setHi(null)} onFocus={() => setHi(i)} onBlur={() => setHi(null)} />
        ))}
      </svg>
      {hi != null && <Tip x={x(years[hi].key)! + bw / 2} y={6} width={W} title={<>{years[hi].label}{years[hi].partial ? " · so far" : ""}</>}
        rows={[{ label: "Money added", value: inr(years[hi].added), color: addedColor },
          { label: "Growth", value: signed(years[hi].growth), color: years[hi].growth >= 0 ? upColor : downColor },
          ...(years[hi].pct ? [{ label: "Growth %", value: years[hi].pct! }] : [])]} />}
    </div>
  );
}
