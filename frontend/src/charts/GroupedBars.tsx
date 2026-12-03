import { scaleBand, scaleLinear } from "d3-scale";
import { motion, useReducedMotion } from "motion/react";
import { useId, useState, type KeyboardEvent } from "react";
import { inr } from "../lib/format";
import { moneyMax, Tip, uniqueTicks, useWidth } from "./common";

export interface BarSeries { key: string; label: string; color: string; values: number[] }

/** Grouped vertical bars per category (month). Each group is a hit target; click selects it (cross-filter). */
export function GroupedBars({ cats, series, height = 260, selected, onSelect, format = inr, hint }: {
  cats: { key: string; label: string; short: string; status?: string; note?: string }[]; series: BarSeries[]; height?: number;
  selected?: string | null; onSelect?: (key: string) => void; format?: (v: number) => string; hint?: string;
}) {
  const [ref, W] = useWidth<HTMLDivElement>();
  const reduce = useReducedMotion();
  const [hi, setHi] = useState<number | null>(null);
  const hatch = useId().replace(/:/g, "");
  const m = { l: 8, r: 56, t: 10, b: 26 };
  const H = height;
  if (!cats.length) return <div className="empty">No months with data yet.</div>;
  const max = moneyMax(Math.max(0, ...series.flatMap(s => s.values)) * 1.05);
  const x = scaleBand().domain(cats.map(c => c.key)).range([m.l, W - m.r]).paddingInner(0.28).paddingOuter(0.1);
  const y = scaleLinear().domain([0, max]).nice(4).range([H - m.b, m.t]);
  const inner = scaleBand().domain(series.map(s => s.key)).range([0, x.bandwidth()]).paddingInner(0.12);
  const bw = Math.max(1, inner.bandwidth());
  const every = Math.max(1, Math.ceil(cats.length / Math.max(3, Math.floor((W - m.l - m.r) / 52))));
  const step = x.step();
  const kd = (e: KeyboardEvent, i: number) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      const j = Math.max(0, Math.min(cats.length - 1, i + (e.key === "ArrowRight" ? 1 : -1)));
      (e.currentTarget.parentNode?.children[j] as HTMLElement | undefined)?.focus();
    } else if ((e.key === "Enter" || e.key === " ") && onSelect) { e.preventDefault(); onSelect(cats[i].key); }
  };
  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="img" aria-label={`${series.map(s => s.label).join(", ")} by month`}>
        <defs>
          <pattern id={hatch} width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="5" height="5" fill="var(--surface)" opacity="0" /><line x1="0" y1="0" x2="0" y2="5" stroke="var(--surface)" strokeWidth="2.2" />
          </pattern>
        </defs>
        {uniqueTicks(y.ticks(4), format).map(t => (
          <g key={t}>
            <line className={t === 0 ? "base-line" : "grid-line"} x1={m.l} x2={W - m.r} y1={y(t)} y2={y(t)} />
            {t > 0 && <text x={W - m.r + 8} y={y(t) + 4}>{format(t)}</text>}
          </g>
        ))}
        {cats.map((c, i) => {
          const gx = x(c.key)!;
          const dim = selected && selected !== c.key;
          return (
            <g key={c.key} opacity={dim ? 0.35 : 1} style={{ transition: "opacity 180ms" }}>
              {(hi === i || selected === c.key) && <rect x={gx - (step - x.bandwidth()) / 2} y={m.t} width={step} height={H - m.t - m.b} rx={8} fill="var(--surface-2)" opacity={selected === c.key ? 1 : 0.7} />}
              {series.map(s => {
                const v = Math.max(0, s.values[i] || 0), top = y(v), h = H - m.b - top;
                if (h < 0.5) return null;
                const bx = gx + (inner(s.key) || 0), r = Math.min(4, bw / 2, h);
                const d = `M${bx},${H - m.b}V${top + r}Q${bx},${top} ${bx + r},${top}H${bx + bw - r}Q${bx + bw},${top} ${bx + bw},${top + r}V${H - m.b}Z`;
                const incomplete = c.status === "partial" || c.status === "gaps" || c.status === "missing";   // before_data: nothing missing
                if (incomplete) return <g key={s.key}><path d={d} fill={s.color} opacity={0.55} /><path d={d} fill={`url(#${hatch})`} /></g>;
                return <motion.path key={s.key} d={d} fill={s.color} initial={reduce ? false : { scaleY: 0 }} animate={{ scaleY: 1 }}
                  style={{ transformOrigin: `0px ${H - m.b}px`, transformBox: "view-box" }} transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1], delay: Math.min(i, 24) * 0.012 }} />;
              })}
              {(i % every === 0 || selected === c.key) && <text x={gx + x.bandwidth() / 2} y={H - 8} textAnchor="middle" style={selected === c.key ? { fill: "var(--ink)", fontWeight: 600 } : undefined}>{c.short}{c.status === "partial" || c.status === "gaps" || c.status === "missing" ? "*" : ""}</text>}
            </g>
          );
        })}
        <g>
          {cats.map((c, i) => (
            <rect key={c.key} className="hit" x={x(c.key)! - (step - x.bandwidth()) / 2} y={m.t} width={step} height={H - m.t - m.b} fill="transparent"
              tabIndex={0} role="button" aria-label={`${c.label}: ${series.map(s => `${s.label} ${format(s.values[i] || 0)}`).join(", ")}`} aria-pressed={selected === c.key}
              onPointerEnter={() => setHi(i)} onPointerLeave={() => setHi(null)} onFocus={() => setHi(i)} onBlur={() => setHi(null)}
              onClick={() => onSelect?.(c.key)} onKeyDown={e => kd(e, i)} />
          ))}
        </g>
      </svg>
      {hi != null && <Tip x={x(cats[hi].key)! + x.bandwidth() / 2} y={6} width={W} title={cats[hi].note ? <>{cats[hi].label} · <b>{cats[hi].note || (cats[hi].status === "partial" ? "in progress" : "incomplete")}</b></> : cats[hi].label}
        rows={series.map(s => ({ label: s.label, value: format(s.values[hi] || 0), color: s.color }))}
        hint={onSelect ? (selected === cats[hi].key ? "Click to clear" : hint || "Click to focus this month") : undefined} />}
    </div>
  );
}
