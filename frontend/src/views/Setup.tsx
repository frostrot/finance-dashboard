import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useLocation } from "wouter";
import { ApiError } from "../api/errors";
import type { SetupState, SetupStep } from "../api/types";
type SetupStepKey = SetupStep["key"];
import { dataSource } from "../api/source";
import { Icon } from "../components/icons";
import { EASE_OUT } from "../lib/motion";
import { useQuery } from "../lib/url";

// First-run setup, entirely in the browser (no terminal, no assistant): one decision per screen. Secrets (Gmail app
// password, PAN, date of birth, PRAN) live only in this component's state until they are POSTed to the local server,
// which stores them in macOS Keychain; they are cleared after every attempt and never written to browser storage.

const ORDER: SetupStepKey[] = ["welcome", "gmail", "identity", "sms", "profile", "statements", "sync"];
const TITLE: Record<SetupStepKey, string> = { welcome: "Welcome", gmail: "Gmail", identity: "Passwords", sms: "SMS", profile: "About you", statements: "Statements", sync: "First sync" };

export default function Setup({ firstRun = false, onDone }: { firstRun?: boolean; onDone?: () => void }) {
  const [, navigate] = useLocation();
  const [q, setQ] = useQuery();
  const [state, setState] = useState<SetupState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reduce = useReducedMotion();
  const step: SetupStepKey = ORDER.includes(q.step as SetupStepKey) ? (q.step as SetupStepKey) : "welcome";
  const idx = ORDER.indexOf(step);

  const refresh = useCallback(async () => {
    try { setState(await (await dataSource()).setup()); setError(null); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  // live status while waiting on something outside the browser: statements arriving, the first sync
  useEffect(() => {
    if (step !== "statements" && step !== "sync") return;
    const t = setInterval(refresh, step === "sync" ? 2000 : 5000);
    return () => clearInterval(t);
  }, [step, refresh]);

  const go = (k: SetupStepKey) => setQ({ step: k === "welcome" ? null : k });
  const next = () => go(ORDER[Math.min(ORDER.length - 1, idx + 1)]);
  const back = () => go(ORDER[Math.max(0, idx - 1)]);
  const finish = () => { onDone?.(); navigate("/"); };
  const status = (k: SetupStepKey) => state?.steps.find(s => s.key === k);

  return (
    <div className="wizard">
      <header className="wizard-top">
        <span className="brand"><span className="brand-mark"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round"><path d="M4 16l5-6 4 3 7-8" /></svg></span>finboard</span>
        {firstRun
          ? <button className="link faint" onClick={() => onDone?.()}>Look around first</button>
          : <button className="link" onClick={() => navigate("/health")}>Close setup</button>}
      </header>
      <nav className="wizard-rail" aria-label="Setup steps">
        {ORDER.map((k, i) => {
          const s = status(k);
          return (
            <button key={k} className={`rail-step ${k === step ? "current" : ""} ${s?.done ? "done" : ""} ${s?.optional ? "optional" : ""}`} onClick={() => go(k)}
              aria-current={k === step ? "step" : undefined} title={s?.optional ? `${TITLE[k]} (optional)` : TITLE[k]} aria-label={`${TITLE[k]}${s?.optional ? ", optional" : ""}${s?.done ? ", done" : ""}`}>
              <span className="rail-dot">{s?.done ? <Icon name="check" size={12} /> : i + 1}</span>
              <span className="rail-label">{TITLE[k]}</span>
            </button>
          );
        })}
      </nav>
      <main id="main" className="wizard-main">
        {error && !state ? <div className="banner"><Icon name="alert" /> {error}</div> : null}
        <AnimatePresence mode="wait">
          <motion.section key={step} className="wizard-card"
            initial={reduce ? { opacity: 0 } : { opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }} exit={reduce ? { opacity: 0 } : { opacity: 0, x: -24 }}
            transition={{ duration: reduce ? 0 : 0.28, ease: EASE_OUT }}>
            {!state ? <div className="empty">Loading…</div> : {
              welcome: <Welcome next={next} />,
              gmail: <Gmail state={state} refresh={refresh} next={next} back={back} />,
              identity: <Identity state={state} refresh={refresh} next={next} back={back} />,
              sms: <Sms state={state} setState={setState} next={next} back={back} />,
              profile: <Profile state={state} refresh={refresh} next={next} back={back} />,
              statements: <Statements state={state} refresh={refresh} next={next} back={back} />,
              sync: <Sync state={state} refresh={refresh} back={back} finish={finish} />,
            }[step]}
          </motion.section>
        </AnimatePresence>
      </main>
    </div>
  );
}

// ------------------------------------------------------------------ building blocks
function Step({ eyebrow, title, lede, children, footer }: { eyebrow: string; title: string; lede?: ReactNode; children?: ReactNode; footer: ReactNode }) {
  return (
    <>
      <div className="eyebrow">{eyebrow}</div>
      <h1 className="wizard-title">{title}</h1>
      {lede && <p className="wizard-lede">{lede}</p>}
      <div className="wizard-body">{children}</div>
      <div className="wizard-foot">{footer}</div>
    </>
  );
}
function Nav({ back, next, nextLabel = "Continue", nextDisabled, skip }: { back?: () => void; next?: () => void; nextLabel?: string; nextDisabled?: boolean; skip?: () => void }) {
  return (
    <>
      {back ? <button className="btn ghost" onClick={back}>Back</button> : <span />}
      <span style={{ display: "flex", gap: 10, alignItems: "center" }}>
        {skip && <button className="link" onClick={skip}>Skip for now</button>}
        {next && <button className="btn" onClick={next} disabled={nextDisabled}>{nextLabel}</button>}
      </span>
    </>
  );
}
function Done({ children }: { children: ReactNode }) { return <div className="wiz-ok" role="status"><Icon name="check" size={16} /> {children}</div>; }
function Err({ children }: { children: ReactNode }) { return children ? <div className="wiz-err" role="alert"><Icon name="alert" size={16} /> {children}</div> : null; }
function useBusy() {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const run = async (f: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await f(); return true; }
    catch (e) { setErr(e instanceof ApiError || e instanceof Error ? e.message : String(e)); return false; }
    finally { setBusy(false); }
  };
  return { busy, err, run, setErr };
}
function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return <button className="chip" onClick={async () => { try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* clipboard blocked */ } }}>{done ? "Copied" : label}</button>;
}
function Ext({ href, children }: { href: string; children: ReactNode }) {
  return <a className="link" href={href} target="_blank" rel="noreferrer noopener">{children} <Icon name="arrowRight" size={13} /></a>;
}

// ------------------------------------------------------------------ steps
function Welcome({ next }: { next: () => void }) {
  return (
    <Step eyebrow="Welcome" title="Your money, in one calm place"
      lede="finboard reads the bank alerts, statements and fund statements you already receive, and turns them into a private dashboard of your net worth, spending and investments. It updates itself every few minutes."
      footer={<Nav next={next} nextLabel="Get started" />}>
      <ul className="wiz-points">
        <li><Icon name="check" size={16} /><span><b>Stays on this Mac.</b> Your data lives in a file here; nothing is uploaded anywhere.</span></li>
        <li><Icon name="check" size={16} /><span><b>Read-only mail.</b> It reads Gmail and adds a label; it never sends or deletes anything.</span></li>
        <li><Icon name="check" size={16} /><span><b>Secrets in Keychain.</b> Passwords and IDs are stored in macOS Keychain, never in files.</span></li>
      </ul>
      <p className="faint" style={{ fontSize: 13 }}>Setup takes about ten minutes. Optional steps can be done later from Data health → Setup.</p>
    </Step>
  );
}

function Gmail({ state, refresh, next, back }: { state: SetupState; refresh: () => Promise<void>; next: () => void; back: () => void }) {
  const [address, setAddress] = useState("");
  const [pw, setPw] = useState("");
  const [savedAs, setSavedAs] = useState<string | null>(null);
  const { busy, err, run } = useBusy();
  const save = async () => {
    const okay = await run(async () => { const r = await (await dataSource()).setupGmail(address, pw); setSavedAs(r.address || address); });
    setPw("");                         // never keep the app password around
    if (okay) { setAddress(""); await refresh(); }
  };
  const connected = state.gmail.connected;
  return (
    <Step eyebrow="Step 1 · required" title="Connect Gmail"
      lede="Bank and card alerts, statements and fund statements arrive by email, so this is where most of your data comes from. finboard needs an app password: a separate password just for it, which you can revoke any time."
      footer={<Nav back={back} next={next} nextDisabled={!connected} nextLabel={connected ? "Continue" : "Connect to continue"} />}>
      {connected && <Done>Connected: {state.gmail.addresses.join(", ")}{savedAs ? " (just tested)" : ""}</Done>}
      <ol className="wiz-howto">
        <li>Turn on <b>2-Step Verification</b> for your Google account. <Ext href="https://myaccount.google.com/signinoptions/twosv">Open 2-Step Verification</Ext></li>
        <li>Create an <b>app password</b>: name it “finboard”, then copy the 16 letters Google shows. <Ext href="https://myaccount.google.com/apppasswords">Open App passwords</Ext></li>
        <li>Enter your Gmail address and paste the app password below.</li>
      </ol>
      <form className="wiz-form" onSubmit={e => { e.preventDefault(); void save(); }} autoComplete="off">
        <label>Gmail address<input type="email" inputMode="email" value={address} onChange={e => setAddress(e.target.value)} placeholder="you@gmail.com" autoComplete="off" spellCheck={false} required /></label>
        <label>App password<input type="password" value={pw} onChange={e => setPw(e.target.value)} placeholder="16 letters" autoComplete="new-password" spellCheck={false} required /></label>
        <Err>{err}</Err>
        <button className="btn" type="submit" disabled={busy || !address || !pw}>{busy ? "Checking with Google…" : connected ? "Test & add another mailbox" : "Test & save"}</button>
      </form>
    </Step>
  );
}

function Identity({ state, refresh, next, back }: { state: SetupState; refresh: () => Promise<void>; next: () => void; back: () => void }) {
  const [pan, setPan] = useState(""), [name, setName] = useState(""), [dob, setDob] = useState(""), [pran, setPran] = useState("");
  const { busy, err, run } = useBusy();
  const id = state.identity;
  const done = id.pan && id.name && id.dob;
  const save = async () => {
    const body = { ...(pan ? { pan: pan.trim().toUpperCase() } : {}), ...(name ? { name: name.trim() } : {}), ...(dob ? { dob } : {}), ...(pran ? { pran: pran.trim() } : {}) };
    const okay = await run(async () => { await (await dataSource()).setupIdentity(body); });
    if (okay) { setPan(""); setName(""); setDob(""); setPran(""); await refresh(); }
  };
  const stored = (on: boolean) => on ? <span className="pill ok">stored in Keychain</span> : null;
  return (
    <Step eyebrow="Step 2 · required" title="Open your statements"
      lede="Banks, card issuers and fund houses lock their PDF statements with a password made from your PAN, your name and your date of birth. finboard builds those passwords to open them for you."
      footer={<Nav back={back} next={next} nextDisabled={!done} nextLabel={done ? "Continue" : "Save to continue"} />}>
      <p className="wiz-note"><Icon name="info" size={15} /> These are stored only in macOS Keychain on this Mac. They are never written to a file, never shown again, and never sent anywhere.</p>
      <form className="wiz-form" onSubmit={e => { e.preventDefault(); void save(); }} autoComplete="off">
        <label>PAN {stored(id.pan)}<input value={pan} onChange={e => setPan(e.target.value.toUpperCase())} placeholder={id.pan ? "saved: enter again only to change it" : "5 letters · 4 digits · 1 letter"} maxLength={10} autoComplete="off" spellCheck={false} /></label>
        <label>Name as printed on statements {stored(id.name)}<input value={name} onChange={e => setName(e.target.value)} placeholder={id.name ? "saved" : "e.g. JANE DOE"} autoComplete="off" spellCheck={false} /></label>
        <label>Date of birth {stored(id.dob)}<input type="date" value={dob} onChange={e => setDob(e.target.value)} autoComplete="off" /></label>
        <label>PRAN <em className="faint">optional, for NPS statements</em> {stored(id.pran)}<input value={pran} onChange={e => setPran(e.target.value.replace(/\D/g, ""))} placeholder="12 digits" maxLength={12} inputMode="numeric" autoComplete="off" /></label>
        <Err>{err}</Err>
        <button className="btn" type="submit" disabled={busy || (!pan && !name && !dob && !pran)}>{busy ? "Saving…" : "Save to Keychain"}</button>
      </form>
    </Step>
  );
}

const PRIVACY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles";
function Sms({ state, setState, next, back }: { state: SetupState; setState: (s: SetupState) => void; next: () => void; back: () => void }) {
  const { busy, err, run } = useBusy();
  const check = () => run(async () => { const sms = await (await dataSource()).setupSmsCheck(); setState({ ...state, sms }); });
  const s = state.sms;
  return (
    <Step eyebrow="Step 3 · optional" title="Add SMS alerts"
      lede="Banks usually text before they email, so SMS makes the dashboard near real-time. Your Mac can read the texts your iPhone forwards to it, once you allow it."
      footer={<Nav back={back} next={s.full_disk_access ? next : undefined} skip={s.full_disk_access ? undefined : next} />}>
      <div className="wiz-sub">On your iPhone</div>
      <ol className="wiz-howto">
        <li>Open <b>Settings → Apps → Messages → Text Message Forwarding</b>.</li>
        <li>Turn on <b>this Mac</b>.</li>
      </ol>
      <div className="wiz-sub">On this Mac</div>
      <ol className="wiz-howto">
        <li>Open Full Disk Access settings. <a className="link" href={PRIVACY_URL}>Open Privacy &amp; Security <Icon name="arrowRight" size={13} /></a></li>
        <li>Click <b>+</b>, press <span className="kbd">⌘ Command</span> <span className="kbd">Shift</span> <span className="kbd">G</span>, paste this path and press Return:
          <div className="wiz-path"><code>{s.python_path}</code><CopyButton text={s.python_path} label="Copy path" /></div></li>
        <li>Make sure its switch is on, then come back here.</li>
      </ol>
      <div className="wiz-check">
        {s.full_disk_access ? <Done>Full Disk Access is on{s.forwarding_seen ? ", and forwarded texts are arriving" : ""}.</Done>
          : <span className="faint">{s.last_checked ? "Not allowed yet." : "Not checked yet."}</span>}
        <button className="btn ghost" onClick={() => void check()} disabled={busy}>{busy ? "Checking…" : "Check again"}</button>
      </div>
      <Err>{err}</Err>
    </Step>
  );
}

const lines = (s: string) => s.split(/\n|,/).map(x => x.trim()).filter(Boolean);
function Profile({ state, refresh, next, back }: { state: SetupState; refresh: () => Promise<void>; next: () => void; back: () => void }) {
  const p = state.profile;
  const [names, setNames] = useState(p.self_names.join("\n"));
  const [employer, setEmployer] = useState(p.employer || "");
  const [family, setFamily] = useState(p.family_accounts.join("\n"));
  const [fire, setFire] = useState(p.fire_monthly_income ? String(p.fire_monthly_income) : "");
  const [saved, setSaved] = useState(false);
  const { busy, err, run } = useBusy();
  const save = async () => {
    const okay = await run(async () => { await (await dataSource()).setupProfile({ self_names: lines(names), employer: employer.trim() || null, family_accounts: lines(family), fire_monthly_income: fire ? Number(fire.replace(/[^\d]/g, "")) : null }); });
    if (okay) { setSaved(true); await refresh(); next(); }
  };
  return (
    <Step eyebrow="Step 4 · optional" title="A little about you"
      lede="This helps finboard tell your own transfers from spending, recognise your salary, and track your goal. You can change it any time."
      footer={<Nav back={back} next={() => void save()} nextLabel={busy ? "Saving…" : "Save and continue"} nextDisabled={busy} skip={next} />}>
      <form className="wiz-form" onSubmit={e => { e.preventDefault(); void save(); }}>
        <label>Your name as it appears on transfers <em className="faint">one per line</em><textarea rows={2} value={names} onChange={e => setNames(e.target.value)} placeholder={"JANE DOE\nJ DOE"} /></label>
        <label>Employer <em className="faint">so salary is recognised as income</em><input value={employer} onChange={e => setEmployer(e.target.value)} placeholder="e.g. Example Technologies" /></label>
        <label>Family members’ accounts <em className="faint">optional; money to them counts as family support</em><textarea rows={2} value={family} onChange={e => setFamily(e.target.value)} placeholder={"Name or account ending, one per line"} /></label>
        <label>Monthly income you’d like in retirement <em className="faint">optional, today’s ₹; sets your financial-independence goal</em><input inputMode="numeric" value={fire} onChange={e => setFire(e.target.value.replace(/[^\d,]/g, ""))} placeholder="e.g. 1,00,000" /></label>
        <Err>{err}</Err>
        {saved && <Done>Saved</Done>}
      </form>
    </Step>
  );
}

function Statements({ state, refresh, next, back }: { state: SetupState; refresh: () => Promise<void>; next: () => void; back: () => void }) {
  const { err, run } = useBusy();
  // optimistic: the tick shows at once; the server's answer (and later "received") settles it
  const [local, setLocal] = useState<Record<string, boolean>>({});
  const toggle = (key: string, v: boolean) => {
    setLocal(m => ({ ...m, [key]: v }));
    return run(async () => {
      try { await (await dataSource()).setupStatement(key, v); await refresh(); }
      finally { setLocal(m => { const n = { ...m }; delete n[key]; return n; }); }
    });
  };
  return (
    <Step eyebrow="Step 5 · optional" title="Ask for your statements, once"
      lede="Alerts miss about a quarter of transactions. These official statements fill the gaps and make every balance and holding exact. Request each one once; after that they arrive by email and turn green here on their own."
      footer={<Nav back={back} next={next} />}>
      <div className="wiz-statements">
        {state.statements.map(st => (
          <div key={st.key} className={`wiz-statement ${st.received ? "received" : ""}`}>
            <div className="wiz-statement-head">
              <b>{st.label}</b>
              {st.received ? <span className="pill ok"><Icon name="check" size={12} /> received</span> : (local[st.key] ?? st.requested) ? <span className="pill">waiting for it to arrive</span> : null}
            </div>
            <p className="muted" style={{ margin: "4px 0 10px", fontSize: 13.5 }}>{st.why}</p>
            {st.fields.length > 0 && <dl className="wiz-fields">{st.fields.map(f => <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}</dl>}
            <div className="wiz-statement-act">
              {st.link ? <Ext href={st.link}>Open the request page</Ext> : <span className="faint" style={{ fontSize: 13 }}>In your bank’s net banking</span>}
              {!st.received && <label className="wiz-tick"><input type="checkbox" checked={local[st.key] ?? st.requested} onChange={e => void toggle(st.key, e.target.checked)} /> I’ve requested it</label>}
            </div>
          </div>
        ))}
      </div>
      <Err>{err}</Err>
    </Step>
  );
}

function Sync({ state, refresh, back, finish }: { state: SetupState; refresh: () => Promise<void>; back: () => void; finish: () => void }) {
  const { busy, err, run } = useBusy();
  const s = state.sync;
  const start = () => run(async () => { await (await dataSource()).setupSync(); await refresh(); });
  const pctDone = Math.round((s.progress ?? 0) * 100);
  return (
    <Step eyebrow="Last step" title={s.state === "done" ? "You’re all set" : "First sync"}
      lede={s.state === "done" ? "Your dashboard is ready. It keeps itself up to date from now on." : "finboard now reads your past mail and texts and builds your dashboard. The first sync takes 5 to 15 minutes; you can leave this page open."}
      footer={s.state === "done" ? <><button className="btn ghost" onClick={back}>Back</button><button className="btn" onClick={finish}>Open my dashboard</button></>
        : <Nav back={back} />}>
      {!state.gmail.connected && s.state === "idle" && <div className="wiz-err"><Icon name="alert" size={16} /> Connect Gmail first (step 1).</div>}
      {s.state === "idle" && <button className="btn big" onClick={() => void start()} disabled={busy || !state.gmail.connected}>{busy ? "Starting…" : "Start the first sync"}</button>}
      {(s.state === "running" || s.state === "done") && (
        <div className="wiz-sync" aria-live="polite">
          <div className="wiz-sync-top"><b>{s.phase || "Working"}</b><span className="tnum">{pctDone}%</span></div>
          <div className="setup-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pctDone}><i style={{ width: `${pctDone}%` }} /></div>
          <div className="faint tnum" style={{ fontSize: 13 }}>{s.messages.toLocaleString("en-IN")} messages read · {s.transactions.toLocaleString("en-IN")} transactions found</div>
        </div>
      )}
      {s.state === "error" && <div className="wiz-err"><Icon name="alert" size={16} /> {s.error || "The sync stopped."} <button className="link" onClick={() => void start()}>Try again</button></div>}
      <Err>{err}</Err>
    </Step>
  );
}
