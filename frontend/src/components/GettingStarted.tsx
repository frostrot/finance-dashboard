import { useState } from "react";
import { Link } from "wouter";
import type { SetupStep } from "../lib/setup";
import { Icon } from "./icons";

const HIDE_KEY = "finboard.setup.hidden";

/** First-run checklist: friendly, short, every step says why it matters and where to go. */
export function GettingStarted({ steps, compact = false }: { steps: SetupStep[]; compact?: boolean }) {
  const done = steps.filter(s => s.done).length;
  const [hidden, setHidden] = useState(() => { try { return localStorage.getItem(HIDE_KEY) === String(steps.length - done); } catch { return false; } });
  if (!steps.length || done === steps.length || (hidden && compact)) return null;
  const hide = () => { try { localStorage.setItem(HIDE_KEY, String(steps.length - done)); } catch { /* storage may be blocked */ } setHidden(true); };
  if (hidden) return <div className="setup-mini"><button className="link" onClick={() => setHidden(false)}>Getting started: {done} of {steps.length} done</button></div>;
  return (
    <section className="card setup" aria-labelledby="setup-title">
      <div className="card-head">
        <div>
          <div className="eyebrow">Welcome</div>
          <h2 className="section-title" id="setup-title" style={{ marginTop: 4 }}>Getting started</h2>
          <p className="card-note">Your dashboard fills itself in as data arrives. {done} of {steps.length} done.</p>
        </div>
        <span style={{ display: "flex", gap: 14, alignItems: "center" }}>
          <Link href="/setup" className="btn">Open setup</Link>
          {!compact && <button className="link" onClick={hide}>Hide for now</button>}
        </span>
      </div>
      <div className="setup-bar" role="progressbar" aria-valuemin={0} aria-valuemax={steps.length} aria-valuenow={done} aria-label="Setup progress"><i style={{ width: `${done / steps.length * 100}%` }} /></div>
      <ol className="setup-steps">
        {steps.map(s => {
          const body = (
            <>
              <span className={`setup-check ${s.done ? "done" : ""}`} aria-label={s.done ? "done" : "to do"}>{s.done ? <Icon name="check" size={14} /> : null}</span>
              <span className="setup-text">
                <b>{s.label}</b>
                {!s.done && <small>{s.why}{s.how ? <> <span className="setup-how">{s.how}</span></> : null}</small>}
              </span>
              {s.to && !s.done ? <Icon name="chevronRight" className="attn-go" /> : <span />}
            </>
          );
          return <li key={s.key} className={s.done ? "done" : ""}>{s.to && !s.done ? <Link href={s.to} className="setup-row">{body}</Link> : <div className="setup-row">{body}</div>}</li>;
        })}
      </ol>
    </section>
  );
}
