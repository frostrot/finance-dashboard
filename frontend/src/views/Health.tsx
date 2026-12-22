import { Link } from "wouter";
import { useState } from "react";
import { useData, type Snapshot } from "../api/DataContext";
import { field, num, str, type UnparsedFormat } from "../api/types";
import { Icon } from "../components/icons";
import { Table } from "../components/Table";
import { Card, Page, Pill, Section, Stat } from "../components/ui";
import { full, monthShort, num as fnum, pct, timeAgo, when } from "../lib/format";
import { freshness, healthStatus } from "../lib/health";
import { useFire } from "../api/client";
import { GettingStarted } from "../components/GettingStarted";
import { setupSteps } from "../lib/setup";

const KIND: Record<string, string> = { exchange: "Exchange trade alert", tradebook: "Broker tradebook", cas_mf: "MF registrar statement", cas_demat: "Depository statement", bank_statement: "Bank statement", card_statement: "Card statement", bank_balance: "Bank balance", epf_passbook: "EPF passbook", ppf_statement: "PPF statement", nps_statement: "NPS statement", rta_statement: "Registrar statement" };
/** what each check compares, in words (the API sends its short name) */
const CHECK: Record<string, string> = { alert_rollforward: "Bank alerts add up", cas_pre_correction: "Fund and share units, before any correction", networth_jumps: "No unexplained jumps", card_cycle_identity: "Card bills add up", mf_units_vs_cas: "Fund units match the registrar", demat_vs_depository: "Shares match the depository", bank_statement_rollforward: "Bank statements add up", networth_today: "Net worth matches live prices" };
/** the exceptions behind a check, one short line each */
const exception = (f: Rec) => [str(f, "label") ?? str(f, "account"), str(f, "statement") ?? str(f, "as_of") ?? str(f, "date"), num(f, "difference") != null ? `off by ${full(num(f, "difference"))}` : str(f, "reason") ?? str(f, "note")].filter(Boolean).join(" · ");
type Rec = Record<string, unknown>;
const s = (r: unknown, k: string) => { const v = field(r, k); return v == null ? "—" : String(v); };
const okOf = (r: unknown, k = "ok") => { const v = field(r, k); return v === true || v === 1; };

const firstLine = (t: string) => { const l = t.split("\n").find(x => x.trim()) || ""; return l.length > 120 ? `${l.slice(0, 120)}…` : l; };

/** A masked format as a parser request: what an assistant needs, and nothing personal. */
export function parserRequest(f: UnparsedFormat): string {
  return [`A message format finboard does not understand yet (${f.count} message${f.count === 1 ? "" : "s"}, ${(f.first || "").slice(0, 10)} to ${(f.last || "").slice(0, 10)}).`,
    `Channel: ${f.channel} · Sender: ${f.sender}${f.subject ? ` · Subject: ${f.subject}` : ""}`,
    "Personal details are masked: every digit is 9; names, emails, UPI ids and PANs are <...>.", "", "```", f.sample, "```", "",
    "Add a parser in backend/finboard/core/parsers/ with a synthetic test (CLAUDE.md), or say why it carries no money data."].join("\n");
}

function CopyFormat({ f }: { f: UnparsedFormat }) {
  const [done, setDone] = useState(false);
  return <button className="chip" style={{ marginTop: 8 }} onClick={async e => { e.stopPropagation(); try { await navigator.clipboard.writeText(parserRequest(f)); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* clipboard blocked */ } }}>{done ? "Copied" : "Copy as a parser request"}</button>;
}

export default function Health() {
  const { data } = useData();
  const d = data as Snapshot, sys = d.system;
  const hs = healthStatus(sys);
  const fr = freshness(d.version);
  const [snip, setSnip] = useState<number | null>(null);
  const fire = useFire();
  const steps = setupSteps(d, fire.data);
  const checks = sys.verify?.checks || [];
  const passing = checks.filter(c => field(c, "pass") === true).length;
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Data health" }]} eyebrow="Pipeline" title="Data health"
      actions={<Link href="/setup" className="btn ghost">Setup</Link>}
      lede={hs.level === "ok" ? "Everything is syncing, every check passes and every message was understood." : "Syncing works; a few things could use a look. Nothing is ever dropped silently."}>
      <GettingStarted steps={steps} compact />
      {sys.sms_cursor_reset && <div className="banner" role="alert"><Icon name="alert" /> The Messages database was reset or replaced on {when(sys.sms_cursor_reset)}; SMS were rescanned from the start. Check that no messages are missing.</div>}
      <div className="grid g-stats">
        {fr.feeds.map(f => (
          <Stat key={f.key} label={`${f.label}${f.critical ? "" : " (not critical)"}`} value={f.last ? timeAgo(f.last) : "never"} toneOf={f.level === "ok" ? null : -1}
            note={f.last ? `${f.level === "ok" ? "fresh" : f.level === "warn" ? "running late" : "stalled"} · ${when(f.last)}${f.key === "prices" && sys.latest_price_date ? ` · prices dated ${when(sys.latest_price_date)}` : ""}` : "never reported: counts as the oldest feed"} />
        ))}
        {(() => { const m = d.overview.metrics.find(x => x.id === "categorised_share"); return m ? <Stat label="Spend with a real category" value={pct(typeof m.value === "number" ? m.value : null, 0)} note="categorise the rest in one click" to="/review" /> : null; })()}
        <Stat label="Not understood" value={String(sys.unparsed_count)} note="messages kept for a parser" onClick={() => document.getElementById("unparsed")?.scrollIntoView({ behavior: "smooth" })} />
        <Stat label="Checks" value={sys.verify ? `${passing} of ${checks.length} pass` : "not run"} toneOf={hs.verifyFailed ? -1 : sys.verify ? 1 : null}
          note={sys.verify ? "statements vs ledger" : "run: python -m finboard verify"} onClick={() => document.getElementById("verify")?.scrollIntoView({ behavior: "smooth" })} />
      </div>

      <Section title="Coverage by month" note="A month is complete only when every active account has data for it. Gaps name the silent accounts.">
        <Card>
          <div className="coverage" role="list" aria-label="Month coverage">
            {sys.months.map(m => (
              <div key={m.month} role="listitem" className={`cov cov-${m.status}`} title={`${m.month}: ${m.status}${m.gaps.length ? ` · no data from ${m.gaps.map(g => g.label || g.key).join(", ")}` : ""}${m.rows != null ? ` · ${m.rows} rows` : ""}`}>
                <i /><span>{monthShort(m.month)}</span>
              </div>
            ))}
          </div>
          <div className="legend" style={{ marginTop: 12, marginBottom: 0 }}>
            {["complete", "partial", "gaps", "missing", "before_data"].filter(k => k !== "before_data" || sys.months.some(m => m.status === k)).map(k => <span key={k} className="lg"><i className={`cov-key cov-${k}`} />{k === "before_data" ? "before your data" : k}</span>)}
          </div>
        </Card>
      </Section>

      <Section title="Checks against statements" id="verify" note="Independent truths: folio units vs CAS, demat vs depository, bank roll-forward vs statement closing, card billed vs statement.">
        <div className="grid g-2">
          <Card title="Verify">
            {checks.length ? <div className="table-wrap"><Table rows={checks} label="Verify checks" cols={[
              { key: "name", label: "Check", wrap: true, render: r => <span title={r.description}><span className="name">{CHECK[r.name] || r.name.replace(/_/g, " ")}</span>{r.failures.length > 0 && <details className="muted" style={{ fontSize: 13 }}><summary>{r.failures.length} exception{r.failures.length > 1 ? "s" : ""}</summary>{r.failures.map((f, i) => <div key={i}>{exception(f)}</div>)}</details>}</span> },
              { key: "passed", label: "Agree", num: true, render: r => `${r.passed} / ${r.passed + r.failed}` },
              { key: "pass", label: "", render: r => <span className={`status ${okOf(r, "pass") ? "ok" : "bad"}`}><Icon name={okOf(r, "pass") ? "check" : "alert"} size={14} />{okOf(r, "pass") ? "pass" : "look"}</span> },
            ]} /></div> : <div className="empty">{sys.verify ? "No individual checks reported." : "Checks have not run yet."}</div>}
          </Card>
          <Card title="Links between sources" note="How much of each kind of internal movement is matched one-to-one">
            <div className="table-wrap"><Table rows={sys.link_coverage as Rec[]} label="Link coverage" empty="Nothing to link yet." cols={[
              { key: "kind", label: "Link", render: r => <span className="name">{s(r, "kind")}</span> },
              { key: "linked", label: "Linked", num: true, render: r => `${s(r, "linked")} / ${s(r, "eligible")}` },
              { key: "share", label: "", num: true, sortValue: r => (num(r, "linked") || 0) / (num(r, "eligible") || 1), render: r => { const e = num(r, "eligible") || 0, l = num(r, "linked") || 0; return <span className={e && l < e ? "down" : "up"}>{pct(e ? l / e : null, 0)}</span>; } },
            ]} /></div>
            {sys.kind_violations.length > 0 && <div className="banner" style={{ marginTop: 12, marginBottom: 0 }}><Icon name="alert" /> {sys.kind_violations.length} row{sys.kind_violations.length > 1 ? "s break" : " breaks"} the account-type / direction / kind rules (e.g. a card debit marked as a bill payment).</div>}
          </Card>
        </div>
      </Section>

      <Section title="Sync" note="Jobs run automatically by launchd.">
        <Card title="Jobs">
          <div className="table-wrap"><Table rows={sys.jobs as Rec[]} label="Jobs" cols={[
            { key: "job", label: "Job", render: r => <span className="name">{s(r, "job")}</span> },
            { key: "last_run", label: "Last run", render: r => <span className="muted">{str(r, "last_run") ? `${when(str(r, "last_run"))} · ${timeAgo(str(r, "last_run"))}` : "—"}</span> },
            { key: "failures_24h", label: "Failures 24h", num: true, render: r => <span className={num(r, "failures_24h") ? "down" : "faint"}>{s(r, "failures_24h")}</span> },
            { key: "last_ok", label: "Status", render: r => <span className={`status ${okOf(r, "last_ok") ? "ok" : "bad"}`}><Icon name={okOf(r, "last_ok") ? "check" : "alert"} size={14} />{okOf(r, "last_ok") ? "ok" : "failed"}</span> },
          ]} /></div>
          {(sys.jobs as Rec[]).filter(j => str(j, "detail")).map((j, i) => <div key={i} style={{ marginTop: 12 }}><div className="muted" style={{ fontSize: 13 }}><b style={{ color: "var(--ink)" }}>{s(j, "job")}</b> · last error</div><pre className="log">{str(j, "detail")}</pre></div>)}
        </Card>
      </Section>

      <Section title="Holdings reconciliation" id="recon" note="Latest depository / registrar statement units vs ledger units. Stocks are auto-corrected; funds are flagged.">
        <Card>
          {sys.reconciliation.length ? <div className="table-wrap"><Table rows={sys.reconciliation} limit={12} sortable sort="ok" dir={1} label="Holdings reconciliation" rowClass={r => (okOf(r) ? "" : "selected")} cols={[
            { key: "instrument", label: "Asset", render: r => <span className="name">{r.instrument}</span> },
            { key: "scope", label: "Statement", render: r => (r.scope === "registrar" ? "Fund registrar" : "Depository") },
            { key: "as_of", label: "As of", render: r => <span className="muted">{r.as_of}</span> },
            { key: "source_units", label: "Statement units", num: true, render: r => fnum(num(r, "source_units"), 3) },
            { key: "ledger_units", label: "Ledger units", num: true, render: r => fnum(num(r, "ledger_units"), 3) },
            { key: "ok", label: "", sortValue: r => (okOf(r) ? 1 : 0), render: r => <span className={`status ${okOf(r) ? "ok" : "bad"}`}><Icon name={okOf(r) ? "check" : "alert"} size={14} />{okOf(r) ? "match" : "mismatch"}</span> },
          ]} /></div> : <div className="empty">No CAS statement processed yet. CAMS/KFintech/NSDL/CDSL statements emailed to you are picked up automatically.</div>}
        </Card>
      </Section>

      <Section title="Coverage and documents" note="Did every captured message produce data? Which statements define the ledger?">
        <div className="grid g-2">
          <Card title="Coverage by sender" note="Senders with “not understood” need a parser.">
            <div className="table-wrap"><Table rows={sys.coverage as Rec[]} limit={12} sortable sort="not_understood" empty="Nothing captured yet." label="Coverage by sender" cols={[
              { key: "sender", label: "Sender", render: r => <span className="name">{s(r, "channel") === "sms" ? "SMS · " : ""}{s(r, "sender")}</span> },
              { key: "messages", label: "Messages", num: true, sortValue: r => num(r, "messages"), render: r => fnum(num(r, "messages"), 0) },
              { key: "produced", label: "Produced data", num: true, sortValue: r => num(r, "produced"), render: r => fnum(num(r, "produced"), 0) },
              { key: "not_understood", label: "Not understood", num: true, sortValue: r => num(r, "not_understood"), render: r => <span className={num(r, "not_understood") ? "down" : "faint"}>{s(r, "not_understood")}</span> },
            ]} /></div>
          </Card>
          <Card title="Authoritative documents" note="Statements and exports that define the ledger for their date range">
            <div className="table-wrap"><Table rows={sys.documents} limit={12} empty="None yet. Request a CAMS + KFintech CAS (README, one-time setup)." label="Authoritative documents" cols={[
              { key: "kind", label: "Document", render: r => <span className="name">{(KIND[r.kind] || r.kind.replace(/_/g, " ")) + (r.docs > 1 ? ` ×${r.docs}` : "")}</span> },
              { key: "date_from", label: "From", render: r => <span className="muted">{s(r, "date_from")}</span> },
              { key: "date_to", label: "To", render: r => <span className="muted">{s(r, "date_to")}</span> },
              { key: "rows", label: "Rows", num: true, render: r => (r.rows ? fnum(r.rows, 0) : "—") },
            ]} /></div>
          </Card>
        </div>
      </Section>

      <Section title="Not understood" id="unparsed" note="Messages from a bank or app that no parser recognised, grouped by wording. Personal details are masked: digits show as 9, names, emails, UPI ids and PANs as <…>. Copy one to ask for a parser.">
        <Card>
          <div className="table-wrap"><Table rows={sys.unparsed_formats.map((r, i) => ({ ...r, _i: i }))} limit={12} empty="Everything parsed." label="Message formats not understood"
            onRow={r => setSnip(snip === r._i ? null : r._i)} rowClass={r => (r._i === snip ? "selected" : "")} cols={[
              { key: "sender", label: "From", render: r => <span className="name">{r.channel === "sms" ? "SMS · " : ""}{r.sender}</span> },
              { key: "count", label: "Messages", num: true },
              { key: "last", label: "Latest", render: r => <span className="muted">{(r.last || "").slice(0, 10)}</span> },
              { key: "sample", label: "Wording (masked)", wrap: true, render: r => <>
                {r.subject ? r.subject : r._i !== snip && <span className="muted">{firstLine(r.sample)}</span>}
                {r._i === snip && <><pre className="log">{r.sample}</pre><CopyFormat f={r} /></>}
              </> },
            ]} /></div>
          <div className="card-foot"><span className="faint">{sys.unparsed_count} message{sys.unparsed_count === 1 ? "" : "s"} in {sys.unparsed_formats.length} format{sys.unparsed_formats.length === 1 ? "" : "s"}. In a terminal: <code>python -m finboard unparsed</code> prints the same, masked.</span></div>
        </Card>
      </Section>

      <div className="stat-note" style={{ marginTop: 32 }}>Ledger: {s(sys.ledger, "rows")} rows from {s(sys.ledger, "first").slice(0, 10)} to {s(sys.ledger, "last").slice(0, 10)} · version {s(d.version, "ledger_version")} · generated {when(sys.generated)} <Pill>{d.version.oldest_feed ? `oldest feed: ${d.version.oldest_feed}` : "no feeds"}</Pill></div>
    </Page>
  );
}
