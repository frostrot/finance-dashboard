import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Unavailable } from "./errors";
import { dataSource, household } from "./source";
import type { Accounts, Liabilities, Meta, Overview, System, Version } from "./types";

/** What every page needs: the landing summary, accounts and dues, data health, taxonomy and freshness. */
export interface Snapshot { overview: Overview; accounts: Accounts; liabilities: Liabilities; system: System; meta: Meta; version: Version }

interface Ctx {
  data: Snapshot | null; error: string | null; unavailable: Unavailable | null; refreshing: boolean; reload: () => void;
  source: "mock" | "http" | null; version: string | null;
  household: boolean; setHousehold: (on: boolean) => void;
}
const DataCtx = createContext<Ctx>({ data: null, error: null, unavailable: null, refreshing: false, reload: () => {}, source: null, version: null, household: false, setHousehold: () => {} });

// Near-real-time without refetching everything (RULINGS C4): poll /api/version every 7 s and refetch only when
// ledger_version changes. A slow full refresh stays as a safety net.
const VERSION_POLL_MS = 7_000;
const SAFETY_REFRESH_MS = 5 * 60_000;

export function DataProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<Snapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState<Unavailable | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [source, setSource] = useState<"mock" | "http" | null>(null);
  const [version, setVersion] = useState<string | null>(null);
  const [hh, setHh] = useState(household.on);
  const busy = useRef(false);

  const load = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    setRefreshing(true);
    try {
      const src = await dataSource();
      setSource(src.kind);
      const [overview, accounts, liabilities, system, meta, v] = await Promise.all([src.overview(), src.accounts(), src.liabilities(), src.system(), src.meta(), src.version()]);
      setData({ overview, accounts, liabilities, system, meta, version: v });
      setVersion(v.ledger_version);
      setError(null);
      setUnavailable(null);
    } catch (e) {
      if (e instanceof Unavailable) { setUnavailable(e); setError(null); }
      else setError("Dashboard server unreachable. Retrying…");
    } finally {
      busy.current = false;
      setRefreshing(false);
    }
  }, []);

  const versionRef = useRef<string | null>(null);
  versionRef.current = version;
  const poll = useCallback(async () => {
    if (document.visibilityState !== "visible") return;
    try {
      const v = await (await dataSource()).version();
      if (v.ledger_version !== versionRef.current) await load();
      else setData(d => (d ? { ...d, version: v } : d));     // fresher feed times for the pill
    } catch { /* the next full refresh reports errors */ }
  }, [load]);

  useEffect(() => {
    load();
    const p = setInterval(poll, VERSION_POLL_MS);
    const s = setInterval(load, SAFETY_REFRESH_MS);
    const vis = () => { if (document.visibilityState === "visible") poll(); };
    document.addEventListener("visibilitychange", vis);
    return () => { clearInterval(p); clearInterval(s); document.removeEventListener("visibilitychange", vis); };
  }, [load, poll]);
  // Kept for the console-error checker in automation/tools (it calls a global render()).
  useEffect(() => { (window as unknown as { render: () => void }).render = () => { void load(); }; }, [load]);

  const setHousehold = useCallback((on: boolean) => {
    household.on = on;
    setHh(on);
    setVersion(null);          // changes every query key, so views refetch
    void load();
  }, [load]);

  return <DataCtx.Provider value={{ data, error, unavailable, refreshing, reload: load, source, version: `${version}|${hh ? "hh" : ""}`, household: hh, setHousehold }}>{children}</DataCtx.Provider>;
}

export const useData = () => useContext(DataCtx);
