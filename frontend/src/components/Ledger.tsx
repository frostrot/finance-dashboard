import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "wouter";
import { useTxns, type Filters } from "../api/client";
import { full, monthLong } from "../lib/format";
import { href, useQuery } from "../lib/url";
import { Icon } from "./icons";
import { TxnTable } from "./TxnTable";
import { Card, Segmented } from "./ui";

// The one ledger (docs/RULINGS.md C3). The Activity page uses it with every filter in the URL; other pages embed
// it pre-filtered (an account, a category in a month...) with the same columns, sorting, paging and row details,
// plus "Open in Activity" to continue with the full filter set.

const KINDS = [
  { value: "", label: "All" }, { value: "spend", label: "Spending" }, { value: "income", label: "Income" }, { value: "investment", label: "Investments" },
  { value: "card_payment", label: "Card payments" }, { value: "transfer", label: "Own transfers" }, { value: "refund", label: "Refunds" },
  { value: "received_back", label: "Received back" }, { value: "family_in", label: "From family" },
];
export const LEDGER_KEYS = ["q", "month", "group", "category", "merchant", "account", "rail", "kind", "direction", "account_type", "from", "to", "min", "max"] as const;
const LABEL: Record<string, string> = { q: "Search", month: "Month", group: "Group", category: "Category", merchant: "Merchant", account: "Account", rail: "Paid via", kind: "Type", direction: "Direction", account_type: "Account type", from: "From", to: "To", min: "Min", max: "Max" };

export function Ledger({ mode = "embedded", fixed = {}, title, pageSize = 50, hideAccount }: {
  mode?: "page" | "embedded";
  /** filters the host page imposes (not removable here) */
  fixed?: Filters;
  title?: ReactNode;
  pageSize?: number;
  hideAccount?: boolean;
}) {
  const [q, setQ] = useQuery();
  const page = mode === "page";
  const [local, setLocal] = useState<Filters>({});
  const user: Filters = page ? Object.fromEntries(LEDGER_KEYS.map(k => [k, q[k]]).filter(([, v]) => v)) : local;
  const setUser = (patch: Record<string, string | null>) => {
    if (page) setQ(patch, { replace: true });
    else setLocal(prev => { const n = { ...prev } as Record<string, string>; for (const [k, v] of Object.entries(patch)) v ? (n[k] = v) : delete n[k]; return n; });
  };
  const filters: Filters = { ...user, ...fixed };
  const [text, setText] = useState(user.q || "");
  const [limit, setLimit] = useState(pageSize);
  const [sort, setSort] = useState<"ts" | "amount">("ts");
  const input = useRef<HTMLInputElement>(null);
  const res = useTxns(filters, { limit, sort, dir: "desc" });
  const f = res.data?.facets;
  const fkey = JSON.stringify(filters);
  // filters carry stable keys (C27); facets supply the display label for each key
  const labels = new Map<string, string>();
  for (const [dim, list] of Object.entries(f || {})) for (const x of list) labels.set(`${dim}:${x.key}`, x.label ?? x.key);
  const labelOf = (dim: string, key: string) => labels.get(`${dim}:${key}`) || key;

  useEffect(() => { setLimit(pageSize); }, [fkey, sort, pageSize]);
  useEffect(() => { if (page && q.focus) { input.current?.focus(); setQ({ focus: null }, { replace: true }); } }, [q.focus]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setText(user.q || ""); }, [user.q]);
  useEffect(() => {
    const t = setTimeout(() => { if ((user.q || "") !== text) setUser({ q: text || null }); }, 250);
    return () => clearTimeout(t);
  }, [text]); // eslint-disable-line react-hooks/exhaustive-deps

  const removable = LEDGER_KEYS.filter(k => user[k] && !fixed[k] && k !== "kind");
  const sel = (key: "month" | "category" | "account" | "rail", label: string, opts: { key: string; label?: string | null }[], fmt: (k: string) => string) => fixed[key] ? null : (
    <select className="select" aria-label={label} value={user[key] || ""} onChange={e => setUser({ [key]: e.target.value || null })}>
      <option value="">{label}: all</option>
      {user[key] && !opts.some(o => o.key === user[key]) && <option value={user[key]}>{fmt(user[key]!)}</option>}
      {opts.map(o => <option key={o.key} value={o.key}>{o.label || fmt(o.key)}</option>)}
    </select>
  );
  const activityHref = href("/activity", { ...filters, q: user.q });

  return (
    <>
      <div className="filterbar">
        <label className="search">
          <Icon name="search" />
          <span className="sr-only">Search transactions</span>
          <input ref={input} type="search" placeholder="Search merchant, category or account" value={text} onChange={e => setText(e.target.value)}
            onKeyDown={e => { if (e.key === "Escape") { setText(""); (e.target as HTMLInputElement).blur(); } }} />
        </label>
        {sel("month", "Month", [...(f?.month || [])].reverse(), monthLong)}
        {sel("category", "Category", f?.category || [], k => labelOf("category", k))}
        {!hideAccount && sel("account", "Account", f?.account || [], k => labelOf("account", k))}
        {sel("rail", "Paid via", f?.rail || [], k => labelOf("rail", k))}
      </div>
      {!fixed.kind && (
        <div className="chips" role="group" aria-label="Transaction type" style={{ marginBottom: 14 }}>
          {KINDS.map(k => <button key={k.value} className="chip" aria-pressed={(user.kind || "") === k.value} onClick={() => setUser({ kind: k.value || null })}>{k.label}</button>)}
        </div>
      )}
      <div className="active-filters" hidden={!removable.length}>
        {removable.map(k => (
          <button key={k} className="chip filter" onClick={() => { setUser({ [k]: null }); if (k === "q") setText(""); }} aria-label={`Remove ${LABEL[k]} filter`}>
            {LABEL[k]}: {k === "month" ? monthLong(user[k]!) : labelOf(k, user[k]!)} <span className="x">×</span>
          </button>
        ))}
        <button className="link" onClick={() => { setText(""); setUser(Object.fromEntries(LEDGER_KEYS.map(k => [k, null]))); }}>Clear all</button>
      </div>
      <Card title={title ?? (res.data ? `${res.data.total.toLocaleString("en-IN")} transaction${res.data.total === 1 ? "" : "s"}` : "Transactions")}
        note={res.data ? <span className="totals"><span>Money out <b>{full(res.data.debit)}</b></span><span>Money in <b className="up">{full(res.data.credit)}</b></span>{title ? <span>{res.data.total.toLocaleString("en-IN")} transactions</span> : null}</span> : undefined}
        actions={<div style={{ display: "flex", gap: 14, alignItems: "center" }}>
          <Segmented label="Sort" value={sort} onChange={setSort} options={[{ value: "ts", label: "Newest" }, { value: "amount", label: "Largest" }]} />
          {!page && <Link className="link" href={activityHref}>Open in Activity <Icon name="arrowRight" size={14} /></Link>}
        </div>}>
        <div className={`table-wrap ${res.loading ? "loading-dim" : ""}`}>
          {res.data ? <TxnTable rows={res.data.rows} hideAccount={hideAccount} /> : <div className="empty">{res.error || "Loading…"}</div>}
        </div>
        {res.data && res.data.total > res.data.rows.length && (
          <div className="card-foot" style={{ justifyContent: "center" }}>
            <button className="chip" onClick={() => setLimit(l => Math.min(1000, l + (page ? 100 : pageSize * 2)))} disabled={limit >= 1000}>
              Show more ({res.data.rows.length} of {res.data.total.toLocaleString("en-IN")})
            </button>
          </div>
        )}
      </Card>
    </>
  );
}
