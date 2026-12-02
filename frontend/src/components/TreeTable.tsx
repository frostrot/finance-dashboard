import { motion, useReducedMotion } from "motion/react";
import { Fragment, type ReactNode } from "react";
import type { UiNode } from "../api/types";
import { classColor } from "../lib/colors";
import { inr, pct, signed } from "../lib/format";
import { useQuery } from "../lib/url";
import { Icon } from "./icons";
import { Ledger } from "./Ledger";

// One component for every hierarchy (RULINGS C2): spending group > category > merchant > transactions, income, and
// net worth class > platform > holding (> lots in the holding drawer). The caller fetches the contract tree and
// adapts it with fromTree / fromNetworth; the open branch is URL state (?path=a/b/c), so a drill-down is shareable
// and the back button closes it. A node's `filters` passed to the ledger list exactly its rows (docs/API.md).

const SEP = "/";
// the query string is URL-encoded by URLSearchParams; only a "/" inside a key needs escaping here
export const encodePath = (p: string[]) => p.map(k => k.replace(/%/g, "%25").replace(/\//g, "%2F")).join(SEP);
export const decodePath = (s?: string) => (s ? s.split(SEP).map(k => k.replace(/%2F/g, "/").replace(/%25/g, "%")) : []);

export function TreeTable({ root, loading, error, param = "path", compareLabel, deltaGood = "down", onInstrument, footer, valueLabel = "Amount", ledgerExtra }: {
  root: UiNode | null; loading?: boolean; error?: string | null; param?: string;
  /** what the delta column means, e.g. "vs last month" or "gain" */
  compareLabel: string;
  /** which direction of change is good (spending: down; income and net worth: up) */
  deltaGood?: "up" | "down";
  /** net worth: open an instrument's detail */
  onInstrument?: (key: string) => void;
  footer?: ReactNode;
  valueLabel?: string;
  /** extra filters for the leaf ledger (e.g. kind=spend) */
  ledgerExtra?: Record<string, string>;
}) {
  const [q, setQ] = useQuery();
  const reduce = useReducedMotion();
  const path = decodePath(q[param]);
  const setPath = (p: string[]) => setQ({ [param]: p.length ? encodePath(p) : null });

  if (!root) return <div className="empty">{error || (loading ? "Loading…" : "")}</div>;
  if (!root.children.length) return <div className="empty">Nothing to break down for this period.</div>;

  const rows: { n: UiNode; depth: number; trail: string[] }[] = [];
  const walk = (nodes: UiNode[], depth: number, trail: string[]) => {
    for (const n of nodes) {
      rows.push({ n, depth, trail: [...trail, n.key] });
      if (path[depth] === n.key && n.children.length) walk(n.children, depth + 1, [...trail, n.key]);
    }
  };
  walk(root.children, 0, []);
  let selected: UiNode | undefined, level: UiNode[] = root.children;
  for (const k of path) { selected = level.find(n => n.key === k); level = selected?.children || []; }
  const leaf = selected && !selected.children.length && selected.filters && !selected.others ? selected : undefined;

  const toggle = (r: (typeof rows)[number]) => {
    if (r.n.instrument && onInstrument) { onInstrument(r.n.instrument); return; }
    const open = path[r.depth] === r.n.key;
    setPath(open ? r.trail.slice(0, -1) : r.trail);
  };
  const delta = (n: UiNode) => {
    if (n.delta == null) return <span className="faint">—</span>;
    const good = deltaGood === "up" ? n.delta >= 0 : n.delta <= 0;
    return <span className={Math.abs(n.delta) < 0.5 ? "faint" : good ? "up" : "down"} title={n.deltaPct != null ? pct(n.deltaPct) : undefined}>{signed(n.delta)}</span>;
  };
  const labelAt = (i: number) => { let lv = root.children, n: UiNode | undefined; for (const k of path.slice(0, i + 1)) { n = lv.find(x => x.key === k); lv = n?.children || []; } return n?.label || path[i]; };

  return (
    <div className={loading ? "loading-dim" : ""}>
      <div className="table-wrap">
        <table className="tbl tree" aria-label={`${root.label} breakdown`} role="treegrid">
          <thead><tr><th>{root.label}</th><th className="num">{valueLabel}</th><th className="num">Share</th><th className="num">{compareLabel}</th></tr></thead>
          <tbody>
            {rows.map(r => {
              const open = path[r.depth] === r.n.key;
              const sel = open && r.depth === path.length - 1;
              const color = r.n.cls ? classColor(r.n.cls) : r.n.liability ? "var(--down)" : "var(--accent)";
              const expandable = r.n.children.length > 0 || (!!r.n.filters && !r.n.others);
              return (
                <Fragment key={r.trail.join(SEP)}>
                  <motion.tr className={`clickable ${sel ? "selected" : ""} depth-${Math.min(r.depth, 3)}`} tabIndex={0} role="row" aria-level={r.depth + 1}
                    aria-expanded={r.n.children.length ? open : undefined}
                    initial={reduce || r.depth === 0 ? false : { opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.2 }}
                    onClick={() => toggle(r)} onKeyDown={e => {
                      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(r); }
                      else if (e.key === "ArrowRight" && r.n.children.length && !open) setPath(r.trail);
                      else if (e.key === "ArrowLeft" && open) setPath(r.trail.slice(0, -1));
                    }}>
                    <td>
                      <span className="tree-label" style={{ paddingLeft: r.depth * 22 }}>
                        <span className={`tree-chev ${open ? "open" : ""}`} aria-hidden>{expandable ? <Icon name="chevronRight" size={14} /> : r.n.instrument ? <Icon name="arrowRight" size={13} /> : null}</span>
                        {r.n.cls && r.depth === 0 && <span className="sw" style={{ background: color }} />}
                        <span className={r.depth === 0 ? "name" : ""}>{r.n.label}</span>
                        {r.n.count != null && r.n.count > 0 && r.n.level !== "instrument" && <span className="faint" style={{ fontSize: 12 }}>{r.n.count}</span>}
                        {r.n.budgetUsed != null && <span className={`pill ${r.n.budgetUsed > 1 ? "bad" : r.n.budgetUsed > 0.85 ? "warn" : ""}`} title="share of budget used">{pct(r.n.budgetUsed, 0)} of budget</span>}
                        {r.n.others && <span className="faint" style={{ fontSize: 12 }}>folded</span>}
                      </span>
                      {r.n.value < 0
                        ? <span className="tree-neg" style={{ marginLeft: r.depth * 22 + 22 }}>nets against the total</span>
                        : <span className="tree-bar" style={{ marginLeft: r.depth * 22 + 22 }}><i style={{ width: `${Math.max(1, Math.min(100, Math.abs(r.n.share || 0) * 100))}%`, background: color }} /></span>}
                    </td>
                    <td className={`num ${r.n.value < 0 ? "up" : ""}`}>{r.n.value < 0 ? `−${inr(-r.n.value)}` : inr(r.n.value)}</td>
                    <td className="num faint">{r.n.share == null || r.n.value < 0 ? "—" : pct(r.n.share, 0)}</td>
                    <td className="num">{delta(r.n)}</td>
                  </motion.tr>
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      {path.length > 0 && (
        <div className="card-foot">
          <span className="crumbs" style={{ margin: 0 }}>
            <button className="link" onClick={() => setPath([])}>{root.label}</button>
            {path.map((k, i) => <span key={k + i} style={{ display: "inline-flex", gap: 6 }}><span className="sep">/</span>{i < path.length - 1 ? <button className="link" onClick={() => setPath(path.slice(0, i + 1))}>{labelAt(i)}</button> : <span aria-current="page">{labelAt(i)}</span>}</span>)}
          </span>
          {footer}
        </div>
      )}
      {leaf && (
        <div style={{ marginTop: 18 }}>
          <Ledger fixed={{ ...leaf.filters!, ...(ledgerExtra || {}) }} title={`${leaf.label} · transactions`} pageSize={10} />
        </div>
      )}
    </div>
  );
}
