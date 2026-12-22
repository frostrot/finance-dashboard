import type { System, Version } from "../api/types";
import { field, num } from "../api/types";

/** One status for the header pill from /api/system: ok / warn (needs a look) / bad (sync broken). */
export function healthStatus(s: System) {
  const jobs = s.jobs || [];
  const failingJobs = jobs.filter(j => field(j, "last_ok") === 0 || field(j, "last_ok") === false).length;
  const recentFail = jobs.some(j => (num(j, "failures_24h") || 0) > 0);
  const mismatches = (s.reconciliation || []).filter(r => !r.ok).length;
  const verifyFailed = (s.verify?.checks || []).filter(c => field(c, "pass") === false).length;
  const violations = (s.kind_violations || []).length;
  const level: "ok" | "warn" | "bad" = failingJobs && recentFail ? "warn" : failingJobs || mismatches || s.unparsed_recent || verifyFailed || violations ? "warn" : "ok";
  return { level, failingJobs, mismatches, unparsed: s.unparsed_recent, recentFail, verifyFailed, violations };
}

// Freshness (RULINGS C4): how old each critical feed may get before it counts as late.
/** the feeds whose staleness makes the dashboard wrong (C4) */
const LATE_MIN: Record<string, number> = { mail: 30, sms: 30, prices: 26 * 60 };
const LABEL: Record<string, string> = { mail: "Mail", sms: "SMS", prices: "Prices" };
export function freshness(v: Version) {
  // the backend measures each feed against its own cadence (Feed.lag, Feed.late); a feed that never reported is the oldest
  const feeds = Object.entries(v.feeds || {}).map(([key, f]) => {
    const last = f.at;
    const age = f.age_seconds != null ? f.age_seconds / 60 : last ? (Date.now() - new Date(last.length > 10 ? last : last + "T00:00:00").getTime()) / 60000 : Infinity;
    const level: "ok" | "warn" | "bad" = last == null || (f.lag != null && f.lag > 8) ? "bad" : f.late ? "warn" : "ok";
    return { key, label: LABEL[key] || key, last, critical: key in LATE_MIN, age, lag: f.lag ?? Infinity, level };
  });
  const oldest = v.oldest_feed ? feeds.find(f => f.key === v.oldest_feed) || null : feeds.filter(f => f.critical).reduce<(typeof feeds)[number] | null>((a, f) => (!a || f.lag > a.lag ? f : a), null);
  return { feeds, oldest };
}
