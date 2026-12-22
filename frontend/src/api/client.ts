import { useEffect, useRef, useState } from "react";
import { useData } from "./DataContext";
import { Unavailable } from "./errors";
import { dataSource, type CashflowOpts, type DataSource, type Filters, type TreeOpts, type TxnOpts } from "./source";

export type { Filters } from "./source";

/** Run a data-source call. Keeps the previous result on screen while the next loads, and refetches when the
 *  ledger version (or the household toggle) changes (RULINGS C4). */
export function useSourced<T>(key: string | null, run: (s: DataSource, signal: AbortSignal) => Promise<T>) {
  const { version } = useData();
  const [state, setState] = useState<{ data: T | null; loading: boolean; error: string | null; unavailable: boolean }>({ data: null, loading: !!key, error: null, unavailable: false });
  const seq = useRef(0);
  useEffect(() => {
    if (!key) return;
    const id = ++seq.current;
    const ac = new AbortController();
    setState(s => ({ ...s, loading: true }));
    dataSource().then(s => run(s, ac.signal))
      .then(d => { if (id === seq.current) setState({ data: d, loading: false, error: null, unavailable: false }); })
      .catch(e => {
        if (id !== seq.current || e?.name === "AbortError") return;
        setState(s => ({ ...s, loading: false, unavailable: e instanceof Unavailable, error: e instanceof Unavailable ? "Unavailable: the database is missing views this needs." : String(e?.message || e) }));
      });
    return () => ac.abort();
  }, [key, version]); // eslint-disable-line react-hooks/exhaustive-deps
  return state;
}

const clean = (f: Filters) => Object.fromEntries(Object.entries(f).filter(([, v]) => v)) as Filters;

export const useTxns = (filters: Filters, opts: TxnOpts = {}) => {
  const f = clean(filters), o = { limit: 50, ...opts };
  return useSourced(`txns|${JSON.stringify([f, o])}`, (s, sig) => s.txns(f, o, sig));
};
export const useTree = (kind: "spending" | "income", o: TreeOpts) => useSourced(`${kind}|${JSON.stringify(o)}`, (s, sig) => s.tree(kind, o, sig));
export const useCashflow = (o: CashflowOpts) => useSourced(`cashflow|${JSON.stringify(o)}`, (s, sig) => s.cashflow(o, sig));
export const useNetworth = (includeClosed = false) => useSourced(`networth|${includeClosed}`, (s, sig) => s.networth(sig, includeClosed));
export const useMoves = () => useSourced("moves", (s, sig) => s.moves(sig));
export const useYearly = (basis: "calendar" | "fy") => useSourced(`yearly|${basis}`, (s, sig) => s.yearly(basis, sig));
export const useHistory = (step: "day" | "week" | "month" = "week") => useSourced(`history|${step}`, (s, sig) => s.history(step, undefined, sig));
export const useInvestments = (by: "class" | "platform" | "instrument", includeClosed = false) => useSourced(`inv|${by}|${includeClosed}`, (s, sig) => s.investments(by, sig, includeClosed));
/** accounts including closed ones (the snapshot holds the default, closed-hidden list) */
export const useAccountsWithClosed = (on: boolean) => useSourced(on ? "accounts|closed" : null, (s, sig) => s.accounts(sig, true));
export const useHolding = (instrument: string | null) => useSourced(instrument ? `holding|${instrument}` : null, (s, sig) => s.holding(instrument!, sig));
export const useTax = () => useSourced("tax", (s, sig) => s.tax(sig));
export const useSips = () => useSourced("sips", (s, sig) => s.sips(sig));
export const useBenchmark = () => useSourced("benchmark", (s, sig) => s.benchmark(sig));
export const useRecurring = () => useSourced("recurring", (s, sig) => s.recurring({}, sig));
export const useTxnDetail = (id: number | null) => useSourced(id != null ? `txn|${id}` : null, (s, sig) => s.txn(id!, sig));
export const useReview = (period = "12m", top = 25) => useSourced(`review|${period}|${top}`, (s, sig) => s.review(period, top, sig));
export const useFire = () => useSourced("fire", (s, sig) => s.fire(sig));
