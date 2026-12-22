import { useMemo, useState, type ReactNode, type KeyboardEvent } from "react";

export interface Col<T> {
  key: string;
  label: ReactNode;
  num?: boolean;
  render?: (r: T) => ReactNode;
  sortValue?: (r: T) => number | string | null | undefined;
  cls?: (r: T) => string;
  /** hidden unless the table's "more columns" toggle is on */
  extra?: boolean;
  wrap?: boolean;
}

export function Table<T>({ cols, rows, sort, dir = -1, sortable = false, onRow, rowKey, empty = "Nothing yet.", showExtra = false, rowClass, footer, label, canClick, limit }: {
  cols: Col<T>[]; rows: T[]; sort?: string; dir?: 1 | -1; sortable?: boolean; onRow?: (r: T) => void; rowKey?: (r: T, i: number) => string;
  empty?: ReactNode; showExtra?: boolean; rowClass?: (r: T) => string; footer?: ReactNode; label?: string; canClick?: (r: T) => boolean;
  /** show this many rows first, with a "Show all" row under them */
  limit?: number;
}) {
  const [s, setS] = useState<{ key?: string; dir: 1 | -1 }>({ key: sort, dir });
  const [all, setAll] = useState(false);
  const visible = cols.filter(c => showExtra || !c.extra);
  const sorted = useMemo(() => {
    if (!s.key) return rows;
    const c = cols.find(c => c.key === s.key);
    const get = (r: T) => (c?.sortValue ? c.sortValue(r) : (r as Record<string, unknown>)[s.key!]) as number | string | null | undefined;
    return [...rows].sort((a, b) => {
      const x = get(a), y = get(b);
      if (x == null && y == null) return 0;
      if (x == null) return 1;
      if (y == null) return -1;
      return (x > y ? 1 : x < y ? -1 : 0) * s.dir;
    });
  }, [rows, s, cols]);
  if (!rows.length) return <div className="empty">{empty}</div>;
  const key = (e: KeyboardEvent, r: T) => { if (onRow && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onRow(r); } };
  return (
    <table className="tbl" aria-label={label}>
      <thead>
        <tr>
          {visible.map(c => {
            const active = sortable && s.key === c.key;
            return (
              <th key={c.key} className={`${c.num ? "num" : ""} ${sortable ? "sortable" : ""}`}
                aria-sort={active ? (s.dir < 0 ? "descending" : "ascending") : undefined}
                onClick={sortable ? () => setS(p => ({ key: c.key, dir: p.key === c.key ? (-p.dir as 1 | -1) : -1 })) : undefined}
                tabIndex={sortable ? 0 : undefined}
                onKeyDown={sortable ? e => { if (e.key === "Enter") setS(p => ({ key: c.key, dir: p.key === c.key ? (-p.dir as 1 | -1) : -1 })); } : undefined}>
                {c.label}{active ? (s.dir < 0 ? " ↓" : " ↑") : ""}
              </th>
            );
          })}
        </tr>
      </thead>
      <tbody>
        {(limit && !all ? sorted.slice(0, limit) : sorted).map((r, i) => { const click = !!onRow && (!canClick || canClick(r)); return (
          <tr key={rowKey ? rowKey(r, i) : i} className={`${click ? "clickable" : ""} ${rowClass ? rowClass(r) : ""}`}
            onClick={click ? () => onRow!(r) : undefined} tabIndex={click ? 0 : undefined} onKeyDown={click ? e => key(e, r) : undefined}>
            {visible.map(c => (
              <td key={c.key} className={`${c.num ? "num" : ""} ${c.wrap ? "wrap" : ""} ${c.cls ? c.cls(r) : ""}`}>
                {c.render ? c.render(r) : String((r as Record<string, unknown>)[c.key] ?? "—")}
              </td>
            ))}
          </tr>
        ); })}
        {limit && rows.length > limit && <tr><td colSpan={visible.length}><button className="link" onClick={() => setAll(v => !v)}>{all ? "Show fewer" : `Show all ${rows.length}`}</button></td></tr>}
        {footer}
      </tbody>
    </table>
  );
}
