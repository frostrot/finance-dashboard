import { lazy, Suspense, useEffect, useState } from "react";
import { MotionConfig, motion } from "motion/react";
import { Link, Route, Switch, useLocation } from "wouter";
import { DataProvider, useData } from "./api/DataContext";
import type { SetupState } from "./api/types";
import { dataSource } from "./api/source";
import { Icon, type IconName } from "./components/icons";
import { freshness, healthStatus } from "./lib/health";
import { spring } from "./lib/motion";
import { timeAgo, when } from "./lib/format";
import Overview from "./views/Overview";

const Investments = lazy(() => import("./views/Investments"));
const Cashflow = lazy(() => import("./views/Cashflow"));
const Accounts = lazy(() => import("./views/Accounts"));
const AccountDetail = lazy(() => import("./views/AccountDetail"));
const Activity = lazy(() => import("./views/Activity"));
const Health = lazy(() => import("./views/Health"));
const Setup = lazy(() => import("./views/Setup"));
const Goal = lazy(() => import("./views/Goal"));
const Review = lazy(() => import("./views/Review"));

// data-tab names are kept from the previous UI so automation/tools/screenshot.mjs keeps working.
const NAV: { to: string; label: string; short: string; tab: string; icon: IconName }[] = [
  { to: "/", label: "Overview", short: "Overview", tab: "overview", icon: "overview" },
  { to: "/investments", label: "Investments", short: "Invest", tab: "invest", icon: "invest" },
  { to: "/cashflow", label: "Cash flow", short: "Cash", tab: "cash", icon: "cash" },
  { to: "/accounts", label: "Accounts", short: "Accounts", tab: "accounts", icon: "accounts" },
  { to: "/activity", label: "Activity", short: "Activity", tab: "activity", icon: "activity" },
];
const isActive = (to: string, loc: string) => (to === "/" ? loc === "/" : loc.startsWith(to));

function useTheme() {
  const media = () => window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  const [theme, setTheme] = useState<"light" | "dark">(() => (document.documentElement.dataset.theme as "light" | "dark") || media());
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch { /* storage may be blocked */ }
    setTheme(next);
  };
  return [theme, toggle] as const;
}

function Shell() {
  const [loc, navigate] = useLocation();
  const [setup, setSetup] = useState<SetupState | null>(null);
  const [setupDismissed, setSetupDismissed] = useState(false);
  useEffect(() => { dataSource().then(s => s.setup()).then(setSetup).catch(() => setSetup(null)); }, []);
  const { data, error, unavailable, refreshing, source, household, setHousehold } = useData();
  const [theme, toggleTheme] = useTheme();
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => { const f = () => setScrolled(window.scrollY > 8); f(); addEventListener("scroll", f, { passive: true }); return () => removeEventListener("scroll", f); }, []);
  useEffect(() => { window.scrollTo({ top: 0 }); }, [loc]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.metaKey || e.ctrlKey || e.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable) return;
      if (document.querySelector(".drawer")) return;
      const n = Number(e.key);
      if (n >= 1 && n <= 5) navigate(NAV[n - 1].to);
      else if (e.key === "6") navigate("/health");
      else if (e.key === "t") toggleTheme();
      else if (e.key === "/") { e.preventDefault(); navigate("/activity?focus=1"); }
      else return;
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [navigate, toggleTheme]);
  useEffect(() => {
    const page = NAV.find(n => isActive(n.to, loc))?.label || (loc.startsWith("/health") ? "Data health" : "");
    document.title = page && page !== "Overview" ? `${page} · finboard` : "finboard";
  }, [loc]);

  const hs = data ? healthStatus(data.system) : null;
  const fr = data ? freshness(data.version) : null;
  const oldest = fr?.oldest;
  const pillLevel = error || unavailable ? "bad" : !hs ? "warn" : [hs.level, oldest?.level || "ok"].includes("bad") ? "bad" : [hs.level, oldest?.level].includes("warn") ? "warn" : "ok";
  const pillTitle = error || (fr ? `Freshness: ${fr.feeds.map(f => `${f.label} ${f.last ? timeAgo(f.last) : "never"}`).join(" · ")}. Click for data health.` : "Loading");
  // first run (RULINGS round 3): the setup wizard replaces the dashboard until Gmail is connected and data exists;
  // /setup reopens it any time (from Data health)
  if (loc.startsWith("/setup") || (setup?.first_run && !setupDismissed))
    return <Suspense fallback={<div className="boot"><div className="boot-mark" /></div>}><Setup firstRun={!!setup?.first_run && !loc.startsWith("/setup")} onDone={() => setSetupDismissed(true)} /></Suspense>;

  return (
    <>
      <a className="skip" href="#main">Skip to content</a>
      {source === "mock" && (
        <div className="demo-banner" role="alert">
          <Icon name="alert" size={16} />
          <span><b>Demo data, not yours.</b> Every number on this page belongs to a fictional investor.</span>
          <a href={location.pathname}>Show my data</a>
        </div>
      )}
      {source !== "mock" && setup?.demo && (
        <div className="demo-banner" role="alert">
          <Icon name="alert" size={16} />
          <span><b>Demo database, not yours.</b> Every number here belongs to a fictional person, built by <code>python -m finboard demo</code>.</span>
          <a href="/setup">Connect your data</a>
        </div>
      )}
      <header className={`topbar ${scrolled ? "scrolled" : ""} ${source === "mock" || setup?.demo ? "demo" : ""}`}>
        <div className="topbar-in">
          <Link href="/" className="brand" aria-label="finboard home">
            <span className="brand-mark"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round"><path d="M4 16l5-6 4 3 7-8" /></svg></span>
            finboard
          </Link>
          <nav className="nav" id="tabs" aria-label="Primary">
            {NAV.map(n => {
              const on = isActive(n.to, loc);
              return (
                <Link key={n.to} href={n.to} className="nav-link" data-tab={n.tab} aria-current={on ? "page" : undefined}>
                  {on && <motion.span layoutId="nav-pill" className="nav-pill" transition={spring.snappy} />}
                  <span>{n.label}</span>
                </Link>
              );
            })}
          </nav>
          <div className="topbar-right">
            <Link href="/health" className="health-pill" data-tab="health" aria-current={loc.startsWith("/health") ? "page" : undefined}
              title={pillTitle} aria-label={`Data freshness and health. ${pillTitle}`}>
              <span className={`dot ${pillLevel === "ok" ? "" : pillLevel}`} />
              <span className="hp-text">{unavailable ? "Unavailable" : error ? "Offline" : !data ? "Loading…" : oldest ? `${oldest.label} ${oldest.last ? timeAgo(oldest.last) : "never"}${oldest.level !== "ok" ? " · late" : ""}` : "No feeds yet"}</span>
            </Link>
            <button className="icon-btn" onClick={toggleTheme} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`} title="Toggle theme (t)">
              <Icon name={theme === "dark" ? "sun" : "moon"} />
            </button>
          </div>
        </div>
        {refreshing && data && <motion.div className="refresh-bar" initial={{ width: "0%" }} animate={{ width: "80%" }} transition={{ duration: 2, ease: "easeOut" }} />}
      </header>

      {!data ? (
        unavailable ? <UnavailablePanel missing={unavailable.missing} hint={unavailable.hint} /> :
        <div className="boot" role="status"><div className="boot-mark" style={error ? { animation: "none", opacity: 0.35 } : undefined} /><div>{error || "Loading your dashboard…"}</div></div>
      ) : (
        <Suspense fallback={<div className="boot"><div className="boot-mark" /></div>}>
          {error && <div style={{ maxWidth: "var(--maxw)", margin: "16px auto 0", padding: "0 var(--gutter)" }}><div className="banner"><Icon name="alert" /> {error} Showing the last loaded data.</div></div>}
          <Switch>
            <Route path="/" component={Overview} />
            <Route path="/investments" component={Investments} />
            <Route path="/cashflow" component={Cashflow} />
            <Route path="/accounts" component={Accounts} />
            <Route path="/accounts/:key">{p => <AccountDetail accountKey={decodeURIComponent(p.key)} />}</Route>
            <Route path="/activity" component={Activity} />
            <Route path="/health" component={Health} />
            <Route path="/goal" component={Goal} />
            <Route path="/review" component={Review} />
            <Route><main className="page"><div className="empty">Page not found. <Link href="/" className="link">Go to Overview</Link></div></main></Route>
          </Switch>
          <footer className="footer">
            <span>{source === "mock" ? "Demo mode: synthetic data generated in the browser." : "Local and private: data stays on this Mac."}</span>
            <label style={{ display: "inline-flex", gap: 6, alignItems: "center", cursor: "pointer" }} title="Include family members' accounts (include_family=1)">
              <input type="checkbox" checked={household} onChange={e => setHousehold(e.target.checked)} /> Household view
            </label>
            <span>Updated {new Date(data.overview.asof).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })} · prices {data.version.feeds.prices?.at ? when(data.version.feeds.prices.at) : "—"} · <span className="kbd">1</span>–<span className="kbd">6</span> navigate · <span className="kbd">/</span> search · <span className="kbd">t</span> theme</span>
          </footer>
        </Suspense>
      )}

      <nav className="bottomnav" aria-label="Primary">
        {NAV.map(n => (
          <Link key={n.to} href={n.to} data-tab={n.tab} aria-current={isActive(n.to, loc) ? "page" : undefined}>
            <Icon name={n.icon} />{n.short}
          </Link>
        ))}
      </nav>
    </>
  );
}

export function App() {
  return (
    <MotionConfig reducedMotion="user">
      <DataProvider><Shell /></DataProvider>
    </MotionConfig>
  );
}

/** The database lacks views the API needs (HTTP 503). Say so plainly; never show zeros (RULINGS C5). */
function UnavailablePanel({ missing, hint }: { missing: string[]; hint: string | null }) {
  return (
    <main id="main" className="page">
      <div className="card" role="alert" style={{ maxWidth: 720, margin: "48px auto" }}>
        <div className="eyebrow">Data unavailable</div>
        <h1 className="page-title" style={{ fontSize: 30 }}>The dashboard can’t show your numbers yet</h1>
        <p className="lede">The database is missing parts the dashboard reads, so nothing is shown rather than wrong or empty figures.</p>
        {hint && <p className="lede"><b>What to do:</b> {hint}</p>}
        {missing.length > 0 && <><div className="subhead">Missing</div><pre className="log">{missing.join("\n")}</pre></>}
      </div>
    </main>
  );
}
