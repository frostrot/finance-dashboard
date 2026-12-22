import { useLayoutEffect, useState, type ReactNode } from "react";

/** Measure an element's width so charts draw at real pixels (crisp text, no viewBox scaling). */
export function useWidth<T extends HTMLElement>(fallback = 640) {
  // state, not a ref object: a chart that first shows "loading" mounts its box later, and must still be measured
  const [el, ref] = useState<T | null>(null);
  const [w, setW] = useState(fallback);
  useLayoutEffect(() => {
    if (!el) return;
    setW(el.clientWidth || fallback);
    const ro = new ResizeObserver(([e]) => { const cw = Math.round(e.contentRect.width); if (cw > 0) setW(cw); });
    ro.observe(el);
    return () => ro.disconnect();
  }, [el, fallback]);
  return [ref, w] as const;
}

export interface TipRow { label: string; value: string; color?: string; total?: boolean }

/** Tooltip: value leads, label follows; keyed with a short line in the series colour. */
export function Tip({ x, y, width, title, rows, hint }: { x: number; y: number; width: number; title: ReactNode; rows: TipRow[]; hint?: ReactNode }) {
  const TW = 220;
  const left = x + 16 + TW > width ? Math.max(0, x - 16 - TW) : x + 16;
  return (
    <div className="tip" style={{ left, top: Math.max(0, y), width: TW }} role="status" aria-live="polite">
      <div className="tip-title">{title}</div>
      {rows.map((r, i) => (
        <div className={`tip-row ${r.total ? "total" : ""}`} key={i}>
          <span>{r.color && <i style={{ background: r.color }} />}{r.label}</span>
          <b>{r.value}</b>
        </div>
      ))}
      {hint && <div className="tip-hint">{hint}</div>}
    </div>
  );
}

export function niceMax(v: number) {
  if (v <= 0) return 1;
  const mag = 10 ** Math.floor(Math.log10(v));
  const n = v / mag;
  return ([1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(s => s >= n) || 10) * mag;
}

/** Money axes never collapse: an all-zero or tiny domain gets a sane minimum (₹1k by default). */
export function moneyMax(max: number, floor = 1000) {
  return Number.isFinite(max) && max > floor ? max : floor;
}
/** Drop ticks whose formatted label repeats a previous one (e.g. ₹0.2k and ₹0.3k both shown as "₹0"). */
export function uniqueTicks(ticks: number[], fmt: (v: number) => string) {
  const seen = new Set<string>();
  return ticks.filter(t => { const l = fmt(t); if (seen.has(l)) return false; seen.add(l); return true; });
}
/** A flat or empty series still gets a visible domain around its value. */
export function padDomain(lo: number, hi: number): [number, number] {
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return [0, 1];
  if (hi - lo < Math.max(Math.abs(hi) * 0.01, 1e-9)) { const d = Math.max(Math.abs(hi) * 0.05, 1); return [lo - d, hi + d]; }
  return [lo, hi];
}
