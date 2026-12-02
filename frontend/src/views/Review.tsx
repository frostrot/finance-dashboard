import { useEffect, useState } from "react";
import { Link } from "wouter";
import { useReview } from "../api/client";
import { useData, type Snapshot } from "../api/DataContext";
import { ApiError } from "../api/errors";
import { dataSource } from "../api/source";
import type { ReviewRow } from "../api/types";
import { refLabel } from "../api/types";
import { Icon } from "../components/icons";
import { Card, Page, Pill, Section, Segmented, Stat } from "../components/ui";
import { full, inr, pct, when } from "../lib/format";
import { href } from "../lib/url";

// Categorise the spend that has no real category (REVIEW-2 N6). The backend ranks merchants and suggests a rule;
// "Make this a rule" appends it to config.json category_rules, then resolve runs in the background and the row
// disappears when the ledger version changes. Until the write endpoint exists, the rule is a copyable snippet.

type State = { status: "idle" | "saving" | "saved" | "error"; message?: string };

export default function Review() {
  const { data } = useData();
  const d = data as Snapshot;
  const [period, setPeriod] = useState<"3m" | "12m" | "all">("12m");
  const r = useReview(period, 25);
  const x = r.data;
  const categories = d.meta.taxonomy.spend.flatMap(g => g.categories.map(c => ({ group: g.group, category: c }))).filter(c => !/^(Other|Uncategorised)$/.test(c.category));
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Cash flow", to: "/cashflow" }, { label: "Categorise" }]} eyebrow="Make the breakdown meaningful" title="Categorise spending"
      lede="These merchants carry spend with no real category, biggest first. Give each a category once; a rule applies it to every past and future transaction."
      actions={<Segmented label="Period" value={period} onChange={setPeriod} options={[{ value: "3m", label: "3M" }, { value: "12m", label: "12M" }, { value: "all", label: "All" }]} />}>
      <div className="grid g-stats">
        <Stat label="Spend with a real category" value={pct(x?.categorised_share, 0)} toneOf={x?.categorised_share != null ? (x.categorised_share >= 0.9 ? 1 : -1) : null} note={x ? x.period.label : undefined} />
        <Stat label="Unclassified spend" value={inr(x?.unclassified)} note={x ? `of ${inr(x.spend)} spent` : undefined} />
        <Stat label="Merchants to review" value={x ? String(x.merchants) : "—"} note="each rule clears one merchant for good" />
      </div>
      <Section title="Biggest first" note={x?.how_to_fix}>
        <Card>
          {!x ? <div className="empty">{r.error || "Loading…"}</div> : x.rows.length === 0 ? <div className="empty"><Icon name="check" /> Everything has a category.</div> : (
            <div className="review">{x.rows.map(row => <ReviewItem key={row.merchant.key || row.merchant.label} row={row} categories={categories} />)}</div>
          )}
        </Card>
      </Section>
    </Page>
  );
}

function ReviewItem({ row, categories }: { row: ReviewRow; categories: { group: string; category: string }[] }) {
  const [category, setCategory] = useState("");
  const [state, setState] = useState<State>({ status: "idle" });
  const [copied, setCopied] = useState(false);
  const [fallback, setFallback] = useState(false);
  const { version } = useData();
  const [savedAt, setSavedAt] = useState<string | null>(null);
  useEffect(() => { if (state.status === "saved" && savedAt && version !== savedAt) setState({ status: "saved", message: "Applied" }); }, [version]); // eslint-disable-line react-hooks/exhaustive-deps
  const rule = { ...row.suggested_rule, ...(category ? { category } : {}) };
  const snippet = JSON.stringify(rule);
  const save = async () => {
    if (!category) { setState({ status: "error", message: "Pick a category first." }); return; }
    setState({ status: "saving" });
    try {
      const src = await dataSource();
      const mid = Number(row.merchant.key);
      const body = row.merchant.key && Number.isInteger(mid) ? { merchant_id: mid, category } : { pattern: row.suggested_rule.pattern, category };
      const res = await src.addRule(body);
      setSavedAt(version);
      setState({ status: "saved", message: `Saved · ${res.sample_matches} match${res.sample_matches === 1 ? "" : "es"} · recalculating…` });
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 405)) { setFallback(true); setState({ status: "error", message: "Saving from the dashboard isn’t available yet: copy the rule into config.json category_rules." }); }
      else setState({ status: "error", message: e instanceof Error ? e.message : String(e) });
    }
  };
  const copy = async () => { try { await navigator.clipboard.writeText(snippet); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { setFallback(true); } };
  return (
    <div className={`review-item ${state.status === "saved" ? "done" : ""}`}>
      <div className="review-main">
        <div className="name">{refLabel(row.merchant)}</div>
        <div className="faint" style={{ fontSize: 12.5 }}>{row.count} transactions over {row.months} month{row.months === 1 ? "" : "s"} · last {when(row.last)} · via {row.rails.join(", ")}</div>
        <Link className="link" style={{ fontSize: 12.5 }} href={href("/activity", Object.fromEntries(Object.entries(row.filters).map(([k, v]) => [k, String(v)])))}>See transactions</Link>
      </div>
      <div className="review-amt tnum"><b>{full(row.amount)}</b><span className="faint">{pct(row.share_of_spend, 1)} of spend</span></div>
      <div className="review-act">
        <select className="select" aria-label={`Category for ${refLabel(row.merchant)}`} value={category} onChange={e => { setCategory(e.target.value); if (state.status === "error") setState({ status: "idle" }); }} disabled={state.status === "saving" || state.status === "saved"}>
          <option value="">Choose a category…</option>
          {[...new Set(categories.map(c => c.group))].map(g => <optgroup key={g} label={g}>{categories.filter(c => c.group === g).map(c => <option key={c.category} value={c.category}>{c.category}</option>)}</optgroup>)}
        </select>
        <button className="chip primary" onClick={save} disabled={state.status === "saving" || state.status === "saved"}>{state.status === "saving" ? "Saving…" : state.status === "saved" ? <><Icon name="check" size={14} /> {state.message}</> : "Make this a rule"}</button>
        <button className="link" onClick={copy} title="Copy the config.json rule">{copied ? "Copied" : "Copy rule"}</button>
      </div>
      {state.status === "error" && <div className="review-err" role="alert">{state.message}</div>}
      {fallback && <pre className="log" style={{ gridColumn: "1 / -1" }}>{`"category_rules": [ … , ${snippet} ]`}</pre>}
      {state.status === "saved" && <div className="review-note"><Pill kind="ok">rule saved</Pill> the breakdown updates when recalculation finishes</div>}
    </div>
  );
}
