import { motion, useReducedMotion } from "motion/react";
import type { ReactNode } from "react";
import { inr } from "../lib/format";
import { EASE_OUT } from "../lib/motion";

export interface BarItem { key: string; label: ReactNode; value: number; target?: number | null; color?: string; valueLabel?: ReactNode; over?: boolean; title?: string; swatch?: string }

/** Horizontal ranked bars. Optional target tick (budget / target allocation) and click-to-select. */
export function BarList({ items, max, onSelect, selected, format = inr, empty = "Nothing yet." }: {
  items: BarItem[]; max?: number; onSelect?: (key: string) => void; selected?: string | null; format?: (v: number) => string; empty?: ReactNode;
}) {
  const reduce = useReducedMotion();
  if (!items.length) return <div className="empty">{empty}</div>;
  const M = max || Math.max(1, ...items.map(i => Math.max(i.value, i.target || 0)));
  return (
    <div className="barlist" role={onSelect ? "list" : undefined}>
      {items.map((i, n) => {
        const inner = (
          <>
            <span className="bar-label" title={typeof i.label === "string" ? i.label : undefined}>
              {i.swatch && <span className="sw" style={{ background: i.swatch }} />}<span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{i.label}</span>
            </span>
            <span className="bar-track">
              <motion.span className="bar-fill" style={{ width: `${Math.max(0, i.value) / M * 100}%`, background: i.color }}
                initial={reduce ? false : { scaleX: 0 }} animate={{ scaleX: 1 }} transition={{ duration: 0.6, ease: EASE_OUT, delay: Math.min(n, 10) * 0.03 }} />
              {i.target != null && <span className="bar-target" style={{ left: `${i.target / M * 100}%` }} title={i.title} />}
            </span>
            <span className="bar-value">{i.valueLabel ?? format(i.value)}</span>
          </>
        );
        const cls = `bar-row ${i.over ? "over" : ""} ${selected && selected !== i.key ? "dim" : ""}`;
        return onSelect
          ? <button key={i.key} className={cls} aria-pressed={selected === i.key} onClick={() => onSelect(i.key)} title={i.title}>{inner}</button>
          : <div key={i.key} className={cls} title={i.title}>{inner}</div>;
      })}
    </div>
  );
}
