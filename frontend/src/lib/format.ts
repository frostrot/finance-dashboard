// Indian number formatting. Compact amounts use lakh (L) and crore (Cr).
const MINUS = "−";

export function inr(v: number | null | undefined, dp?: number): string {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v), sg = v < 0 ? MINUS : "";
  if (a >= 1e7) return `${sg}₹${(a / 1e7).toFixed(dp ?? 2)} Cr`;
  if (a >= 1e5) return `${sg}₹${(a / 1e5).toFixed(dp ?? 2)} L`;
  if (a >= 1e3) return `${sg}₹${(a / 1e3).toFixed(dp ?? 1)}k`;
  return `${sg}₹${a.toFixed(0)}`;
}
/** Whole rupees with Indian grouping: ₹12,34,567 */
export function full(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return (v < 0 ? MINUS : "") + "₹" + Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 });
}
/** Rupees and paise, for balances you compare against a bank app. */
export function paisa(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return (v < 0 ? MINUS : "") + "₹" + Math.abs(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
export function pct(v: number | null | undefined, dp = 1): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${(v * 100).toFixed(dp)}%`.replace("-", MINUS);
}
export function signed(v: number | null | undefined, f: (x: number) => string = x => inr(x)): string {
  if (v == null || Number.isNaN(v)) return "—";
  if (Math.abs(v) < 0.5) return f(0);
  return (v > 0 ? "+" : "") + f(v);
}
export function signedPct(v: number | null | undefined, dp = 1): string {
  if (v == null || Number.isNaN(v)) return "—";
  return (v > 0 ? "+" : "") + pct(v, dp);
}
export const tone = (v: number | null | undefined) => (v == null || Math.abs(v) < 0.5e-9 ? "" : v >= 0 ? "up" : "down");
export function num(v: number | null | undefined, dp = 2): string {
  if (v == null || Number.isNaN(v)) return "—";
  return Number(v).toLocaleString("en-IN", { maximumFractionDigits: dp });
}

const parse = (ts: string) => new Date(ts.length > 10 ? ts : ts + "T00:00:00");
export function when(ts: string | null | undefined): string {
  if (!ts) return "—";
  const d = parse(ts), t = new Date();
  const day = d.toDateString() === t.toDateString() ? "today" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: d.getFullYear() === t.getFullYear() ? undefined : "numeric" });
  return ts.length > 10 && !ts.endsWith("T00:00:00") ? `${day} ${d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false })}` : day;
}
export const dateLong = (ts: string) => parse(ts).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
export const monthLong = (m: string) => new Date(m + "-01T00:00:00").toLocaleDateString("en-IN", { month: "long", year: "numeric" });
export const monthShort = (m: string) => new Date(m + "-01T00:00:00").toLocaleDateString("en-IN", { month: "short" });
export const monthTiny = (m: string) => new Date(m + "-01T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "2-digit" });
export function timeAgo(ts: string | null | undefined): string {
  if (!ts) return "never";
  const s = (Date.now() - parse(ts).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
export const titleCase = (s: string) => s.toLowerCase().replace(/\b([a-z])/g, c => c.toUpperCase());
/** whole days from today to a YYYY-MM-DD date (negative = past) */
export const daysUntil = (date: string) => Math.round((new Date(date.slice(0, 10) + "T00:00:00").getTime() - new Date(new Date().toDateString()).getTime()) / 864e5);
/** A month to hatch and explain: in progress, missing an account, or missing entirely. `before_data` (before the
 *  ledger's first row) has nothing missing and is not plotted at all. */
export const isIncomplete = (status: string) => status === "partial" || status === "gaps" || status === "missing";
