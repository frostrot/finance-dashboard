import { Fragment, useState } from "react";
import { Link } from "wouter";
import { useTxnDetail } from "../api/client";
import type { Txn } from "../api/types";
import { refLabel } from "../api/types";
import { full, when } from "../lib/format";
import { href } from "../lib/url";
import { accountHref } from "./AccountsTable";

const KIND: Record<string, string> = { received_back: "Received back (nets against spend)", family_in: "From family (not income)", spend: "Spend", income: "Income", transfer: "Own transfer", investment: "Investment", redemption: "Redemption", card_payment: "Card payment", refund: "Refund", other: "Other" };

/** Ledger rows. Click a row for its details: where it came from (provenance), links and related views. */
export function TxnTable({ rows, hideAccount = false, empty = "No transactions for this selection." }: { rows: Txn[]; hideAccount?: boolean; empty?: string }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!rows.length) return <div className="empty">{empty}</div>;
  const cols = hideAccount ? 4 : 5;
  return (
    <table className="tbl" aria-label="Transactions">
      <thead><tr><th>When</th><th>Merchant / note</th><th>Category</th>{!hideAccount && <th>Account</th>}<th className="num">Amount</th></tr></thead>
      <tbody>
        {rows.map(r => {
          const isOpen = open === r.id, credit = r.direction === "credit";
          return (
            <Fragment key={r.id}>
              <tr className={`clickable ${isOpen ? "selected" : ""}`} tabIndex={0} aria-expanded={isOpen}
                onClick={() => setOpen(isOpen ? null : r.id)} onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(isOpen ? null : r.id); } }}>
                <td className="muted">{when(r.ts)}</td>
                <td className="name" style={{ maxWidth: 280, overflow: "hidden", textOverflow: "ellipsis" }}>{refLabel(r.merchant)}{r.internal && <span className="pill" style={{ marginLeft: 6 }}>internal</span>}</td>
                <td><span className="pill">{refLabel(r.category, "Uncategorised")}</span></td>
                {!hideAccount && <td className="muted">{refLabel(r.account)}</td>}
                <td className={`num ${credit ? "up" : ""}`}>{credit ? "+" : "−"}{full(r.amount)}{r.currency && r.currency !== "INR" ? <span className="faint"> ({r.currency} {r.amount_orig})</span> : null}{r.refunded ? <span className="faint"> · {full(r.refunded)} refunded</span> : null}</td>
              </tr>
              {isOpen && <tr className="expand-row"><td colSpan={cols}><TxnDetails t={r} /></td></tr>}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

function TxnDetails({ t }: { t: Txn }) {
  const d = useTxnDetail(t.id);
  return (
    <div style={{ display: "grid", gap: 10, fontSize: 13, padding: "4px 0" }}>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 24px" }}>
        <span><span className="faint">Type</span> {KIND[t.kind] || t.kind}</span>
        <span><span className="faint">Paid via</span> {refLabel(t.rail)}</span>
        <span><span className="faint">Group</span> {refLabel(t.group)}</span>
        {t.link_kind && <span><span className="faint">Linked</span> {t.link_kind.replace(/_/g, " ")}</span>}
        <span><span className="faint">Time</span> {t.ts.replace("T", " ").slice(0, 16)}</span>
        {t.uid && <span className="faint" style={{ fontFamily: "ui-monospace, monospace", fontSize: 11.5 }}>{t.uid}</span>}
      </div>
      <div>
        <span className="faint">Where it came from: </span>
        {d.data ? d.data.sources.map((s, i) => (
          <span key={i} style={{ marginRight: 14 }}><b>{s.role.replace(/_/g, " ")}</b> {[s.channel, s.sender, s.subject, s.file_name].filter(Boolean).join(" · ")}{s.received ? ` (${when(s.received)})` : ""}</span>
        )) : <span className="faint">{d.error || "loading…"}</span>}
      </div>
      <div style={{ display: "inline-flex", gap: 14, flexWrap: "wrap" }}>
        {t.merchant.key && <Link className="link" href={href("/activity", { merchant: t.merchant.key })}>All from this merchant</Link>}
        {t.kind === "spend" && t.category.key && <Link className="link" href={href("/cashflow", { category: t.category.key, month: "all" })}>Category trend</Link>}
        <Link className="link" href={accountHref(t.account.key)}>Account</Link>
      </div>
    </div>
  );
}
