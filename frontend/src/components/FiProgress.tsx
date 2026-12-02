import type { FireGoal } from "../api/types";
import { full, inr, pct } from "../lib/format";
import { Icon } from "./icons";

export const yearsText = (y: number | null) => (y == null ? "not on current pace" : y < 1 ? "under a year" : `${y.toFixed(1)} years`);

/** Progress towards FI: used big on the Goal page and compact on the Overview card. */
export function FiProgress({ g, big = false }: { g: FireGoal; big?: boolean }) {
  const p = Math.max(0, Math.min(1, g.progress ?? 0));
  return (
    <div className={`fi ${big ? "big" : ""}`}>
      <div className="fi-top">
        <span className="fi-pct tnum">{pct(g.progress, 0)}</span>
        <span className="muted">of {inr(g.target_corpus_today)} target</span>
      </div>
      <div className="fi-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(p * 100)} aria-label="Progress to financial independence"><i style={{ width: `${p * 100}%` }} /></div>
      <div className="fi-meta">
        <span><Icon name="arrowRight" size={13} /> {g.years_to_fi == null ? "Not on pace yet" : <>FI in <b>{yearsText(g.years_to_fi)}</b>{g.fi_date ? ` (${g.fi_date.slice(0, 4)})` : ""}</>}</span>
        <span className="faint">{full(g.monthly_passive_income)}/month passive income, today’s ₹</span>
      </div>
    </div>
  );
}
