import { area, line, curveMonotoneX } from "d3-shape";
import { scaleLinear, scaleTime } from "d3-scale";
import { useId, useState, type PointerEvent } from "react";
import { dateLong, num } from "../lib/format";
import { padDomain, Tip, useWidth } from "./common";

/** Price history with a soft area, hover readout and an optional reference line (average cost). */
export function Sparkline({ data, height = 140, refValue, refLabel = "Avg cost", color = "var(--accent)" }: {
  data: { date: string; price: number }[]; height?: number; refValue?: number | null; refLabel?: string; color?: string;
}) {
  const [ref, W] = useWidth<HTMLDivElement>(480);
  const gid = useId().replace(/:/g, "");
  const [hi, setHi] = useState<number | null>(null);
  if (data.length < 2) return <div className="empty">No price history for this holding.</div>;
  const H = height, m = { l: 2, r: 2, t: 8, b: 8 };
  const ds = data.map(d => new Date(d.date + "T00:00:00"));
  const vals = data.map(d => d.price).concat(refValue ? [refValue] : []);
  const x = scaleTime().domain([ds[0], ds[ds.length - 1]]).range([m.l, W - m.r]);
  const y = scaleLinear().domain(padDomain(Math.min(...vals) * 0.98, Math.max(...vals) * 1.02)).range([H - m.b, m.t]);
  const ln = line<{ price: number }>().x((_, i) => x(ds[i])).y(d => y(d.price)).curve(curveMonotoneX)(data) || "";
  const ar = area<{ price: number }>().x((_, i) => x(ds[i])).y0(H).y1(d => y(d.price)).curve(curveMonotoneX)(data) || "";
  const move = (e: PointerEvent<SVGRectElement>) => {
    const b = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect();
    const t = x.invert(e.clientX - b.left).getTime();
    let best = 0; ds.forEach((d, i) => { if (Math.abs(d.getTime() - t) < Math.abs(ds[best].getTime() - t)) best = i; });
    setHi(best);
  };
  return (
    <div className="chart" ref={ref} style={{ height: H }}>
      <svg width={W} height={H} role="img" aria-label="Price history">
        <defs><linearGradient id={gid} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor={color} stopOpacity={0.22} /><stop offset="1" stopColor={color} stopOpacity={0} /></linearGradient></defs>
        <path d={ar} fill={`url(#${gid})`} />
        {refValue ? <g><line x1={m.l} x2={W - m.r} y1={y(refValue)} y2={y(refValue)} stroke="var(--ink-3)" strokeDasharray="4 4" /><text x={W - m.r} y={y(refValue) - 6} textAnchor="end">{refLabel} {num(refValue)}</text></g> : null}
        <path d={ln} fill="none" stroke={color} strokeWidth={2} />
        {hi != null && <g pointerEvents="none"><line x1={x(ds[hi])} x2={x(ds[hi])} y1={0} y2={H} stroke="var(--ink-2)" /><circle cx={x(ds[hi])} cy={y(data[hi].price)} r={4} fill={color} stroke="var(--raised)" strokeWidth={2} /></g>}
        <rect x={0} y={0} width={W} height={H} fill="transparent" onPointerMove={move} onPointerDown={move} onPointerLeave={() => setHi(null)} />
      </svg>
      {hi != null && <Tip x={x(ds[hi])} y={0} width={W} title={dateLong(data[hi].date)} rows={[{ label: "Price", value: num(data[hi].price), color }]} />}
    </div>
  );
}
