import { motion, useReducedMotion, animate, useMotionValue, useTransform } from "motion/react";
import { useEffect, useId, useState, type ReactNode } from "react";
import { Link } from "wouter";
import { Icon } from "./icons";
import { useReveal, spring } from "../lib/motion";
import { tone } from "../lib/format";

export function Page({ eyebrow, title, lede, crumbs, actions, children }: {
  eyebrow?: string; title?: ReactNode; lede?: ReactNode; crumbs?: { label: string; to?: string }[]; actions?: ReactNode; children: ReactNode;
}) {
  const reduce = useReducedMotion();
  return (
    <motion.main id="main" className="page" initial={{ opacity: 0, y: reduce ? 0 : 8 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: reduce ? 0 : 0.36, ease: [0.22, 1, 0.36, 1] }}>
      {(crumbs || title || eyebrow) && (
        <header className="page-head">
          {crumbs && <Breadcrumbs items={crumbs} />}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: 16, flexWrap: "wrap" }}>
            <div>
              {eyebrow && <div className="eyebrow">{eyebrow}</div>}
              {title && <h1 className="page-title">{title}</h1>}
              {lede && <p className="lede">{lede}</p>}
            </div>
            {actions}
          </div>
        </header>
      )}
      {children}
    </motion.main>
  );
}

export function Breadcrumbs({ items }: { items: { label: string; to?: string }[] }) {
  return (
    <nav className="crumbs" aria-label="Breadcrumb">
      {items.map((c, i) => (
        <span key={i} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          {i > 0 && <span className="sep" aria-hidden>/</span>}
          {c.to && i < items.length - 1
            ? <Link href={c.to}>{i === 0 && <Icon name="chevronLeft" size={14} />}{c.label}</Link>
            : <span aria-current="page">{c.label}</span>}
        </span>
      ))}
    </nav>
  );
}

export function Section({ title, note, actions, children, id, delay = 0 }: { title?: ReactNode; note?: ReactNode; actions?: ReactNode; children: ReactNode; id?: string; delay?: number }) {
  const reveal = useReveal(delay);
  const hid = useId();
  return (
    <motion.section className="section" id={id} aria-labelledby={title ? hid : undefined} {...reveal}>
      {(title || actions) && (
        <div className="section-head">
          <div>
            {title && <h2 className="section-title" id={hid}>{title}</h2>}
            {note && <p className="section-note">{note}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </motion.section>
  );
}

export function Card({ title, note, actions, children, className = "", footer, onClick, style }: {
  title?: ReactNode; note?: ReactNode; actions?: ReactNode; children?: ReactNode; className?: string; footer?: ReactNode; onClick?: () => void; style?: React.CSSProperties;
}) {
  return (
    <div className={`card ${className}`} onClick={onClick} style={style}>
      {(title || actions) && (
        <div className="card-head">
          <div>{title && <h3 className="card-title">{title}</h3>}{note && <p className="card-note">{note}</p>}</div>
          {actions}
        </div>
      )}
      {children}
      {footer && <div className="card-foot">{footer}</div>}
    </div>
  );
}

/** Chart card with a "Show as table" twin (every chart has an accessible table view). */
export function ChartCard({ title, note, actions, chart, table, legend, className }: {
  title: ReactNode; note?: ReactNode; actions?: ReactNode; chart: ReactNode; table?: ReactNode; legend?: ReactNode; className?: string;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <Card title={title} note={note} actions={actions} className={className}>
      {legend}
      {asTable && table ? <div className="table-wrap">{table}</div> : chart}
      {table && (
        <div className="view-toggle">
          <button className="link" onClick={() => setAsTable(v => !v)} aria-pressed={asTable}>
            <Icon name={asTable ? "chart" : "table"} size={14} /> {asTable ? "Show as chart" : "Show as table"}
          </button>
        </div>
      )}
    </Card>
  );
}

export function Stat({ label, value, note, toneOf, to, onClick }: { label: ReactNode; value: ReactNode; note?: ReactNode; toneOf?: number | null; to?: string; onClick?: () => void }) {
  const body = (
    <>
      <span className="stat-label">{label}</span>
      <span className={`stat-value ${toneOf != null ? tone(toneOf) : ""}`}>{value}</span>
      {note && <span className="stat-note">{note}</span>}
    </>
  );
  if (to) return <Link href={to} className="stat">{body}</Link>;
  if (onClick) return <button className="stat" onClick={onClick}>{body}</button>;
  return <div className="stat">{body}</div>;
}

export function Delta({ value, children }: { value: number | null | undefined; children: ReactNode }) {
  const t = tone(value);
  return (
    <span className={`delta ${t}`}>
      {t && <Icon name={t === "up" ? "arrowUp" : "arrowDown"} size={14} />}
      {children}
    </span>
  );
}

/** Pill-shaped segmented control with a spring-animated selection indicator. */
export function Segmented<T extends string>({ options, value, onChange, label }: { options: { value: T; label: string }[]; value: T; onChange: (v: T) => void; label: string }) {
  const id = useId();
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map(o => (
        <button key={o.value} aria-pressed={o.value === value} onClick={() => onChange(o.value)}>
          {o.value === value && <motion.span layoutId={`seg-${id}`} className="seg-pill" transition={spring.snappy} />}
          <span>{o.label}</span>
        </button>
      ))}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

/** Counts up to `value` once (first mount). Later updates snap, so live refreshes never "spin". */
export function CountUp({ value, format }: { value: number; format: (v: number) => string }) {
  const reduce = useReducedMotion();
  const mv = useMotionValue(reduce ? value : value * 0.82);
  const text = useTransform(mv, v => format(v));
  const [started, setStarted] = useState(false);
  useEffect(() => {
    if (!started && !reduce) {
      setStarted(true);
      const c = animate(mv, value, { duration: 0.9, ease: [0.22, 1, 0.36, 1] });
      return () => c.stop();
    }
    mv.set(value);
  }, [value]); // eslint-disable-line react-hooks/exhaustive-deps
  return <motion.span>{text}</motion.span>;
}

export function Pill({ children, kind }: { children: ReactNode; kind?: "ok" | "warn" | "bad" }) {
  return <span className={`pill ${kind || ""}`}>{children}</span>;
}
