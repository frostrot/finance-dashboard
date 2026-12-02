import { hierarchy, treemap, treemapSquarify } from "d3-hierarchy";
import { motion, useReducedMotion } from "motion/react";
import { useState } from "react";
import { classColor } from "../lib/colors";
import { inr, pct, signed } from "../lib/format";
import { Tip, useWidth } from "./common";

/** One tile: a holding. */
export interface TreemapItem { key: string; label: string; value: number; cls: string; platform: string; gain: number | null; gain_pct: number | null; xirr: number | null }
interface Node { name: string; children?: Node[]; h?: TreemapItem; value?: number }
type Holding = TreemapItem;

/** Holdings sized by current value, grouped and coloured by asset class (or platform when grouped so). Click a tile to open it. */
export function Treemap({ holdings, groupBy, height = 380, onPick, colorBy }: {
  holdings: Holding[]; groupBy: (h: Holding) => string; height?: number; onPick: (h: Holding) => void; colorBy?: (h: Holding) => string;
}) {
  const [ref, W] = useWidth<HTMLDivElement>();
  const reduce = useReducedMotion();
  const [hi, setHi] = useState<{ h: Holding; x: number; y: number } | null>(null);
  const groups = new Map<string, Holding[]>();
  holdings.filter(h => h.value > 0).forEach(h => { const g = groupBy(h); groups.set(g, [...(groups.get(g) || []), h]); });
  if (!groups.size) return <div className="empty">No holdings to show.</div>;
  const root = hierarchy<Node>({ name: "root", children: [...groups].map(([g, hs]) => ({ name: g, children: hs.map(h => ({ name: h.key, h, value: h.value })) })) })
    .sum(d => d.value || 0).sort((a, b) => (b.value || 0) - (a.value || 0));
  const H = W < 560 ? Math.max(300, height * 0.85) : height;
  treemap<Node>().size([W, H]).tile(treemapSquarify.ratio(1.3)).paddingInner(2).paddingOuter(0).round(true)(root);
  const leaves = root.leaves() as unknown as (typeof root & { x0: number; x1: number; y0: number; y1: number })[];
  const total = root.value || 1;
  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="list" aria-label="Holdings treemap">
        {leaves.map((l, i) => {
          const h = l.data.h!;
          const w = l.x1 - l.x0, hh = l.y1 - l.y0;
          const fill = colorBy ? colorBy(h) : classColor(h.cls);
          const showName = w > 70 && hh > 34, showVal = w > 70 && hh > 52;
          const maxChars = Math.floor((w - 16) / 7);
          return (
            <motion.g key={h.key} className="treemap-cell" role="listitem" tabIndex={0}
              aria-label={`${h.label}: ${inr(h.value)}, ${pct(h.value / total)} of shown holdings`}
              initial={reduce ? false : { opacity: 0, scale: 0.96 }} animate={{ opacity: 1, scale: 1 }}
              transition={{ duration: 0.4, delay: Math.min(i, 30) * 0.015, ease: [0.22, 1, 0.36, 1] }}
              style={{ transformOrigin: `${l.x0 + w / 2}px ${l.y0 + hh / 2}px` }}
              onPointerMove={e => { const b = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect(); setHi({ h, x: e.clientX - b.left, y: e.clientY - b.top }); }}
              onPointerLeave={() => setHi(null)} onFocus={() => setHi({ h, x: l.x0 + w / 2, y: l.y0 })} onBlur={() => setHi(null)}
              onClick={() => onPick(h)} onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPick(h); } }}>
              <rect x={l.x0} y={l.y0} width={w} height={hh} rx={Math.min(8, w / 4, hh / 4)} fill={fill} />
              {showName && <text style={h.cls === "Crypto" ? { fill: "#1f1d1a" } : undefined} x={l.x0 + 10} y={l.y0 + 20}>{h.label.length > maxChars ? h.label.slice(0, Math.max(3, maxChars - 1)) + "…" : h.label}</text>}
              {showVal && <text style={h.cls === "Crypto" ? { fill: "#1f1d1a" } : undefined} className="sub" x={l.x0 + 10} y={l.y0 + 37}>{inr(h.value)} · {pct(h.value / total, 0)}</text>}
            </motion.g>
          );
        })}
      </svg>
      {hi && <Tip x={hi.x} y={Math.max(0, hi.y - 20)} width={W} title={hi.h.label} hint="Click for trades and price history"
        rows={[
          { label: "Value", value: inr(hi.h.value), color: colorBy ? colorBy(hi.h) : classColor(hi.h.cls), total: true },
          { label: "Gain", value: `${signed(hi.h.gain)} (${pct(hi.h.gain_pct)})` },
          { label: "XIRR", value: pct(hi.h.xirr) },
          { label: `${hi.h.cls} · ${hi.h.platform}`, value: pct(hi.h.value / total) },
        ]} />}
    </div>
  );
}
