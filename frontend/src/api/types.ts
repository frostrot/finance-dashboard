// UI helpers derived from the generated contract types (types.gen.ts, from backend/finboard/api/schemas.py).
// Views import contract types from here; nothing in this file restates a response shape.
import type { NetworthNode, Ref, TreeNode } from "./types.gen";
export type * from "./types.gen";

export const refKey = (r: Ref | null | undefined) => r?.key ?? "none";
export const refLabel = (r: Ref | null | undefined, fallback = "—") => r?.label ?? r?.key ?? fallback;

/** Read an untyped field from a contract record (System rows, NetworthNode extras, Account.anchor...). */
export function field<T = unknown>(o: unknown, k: string): T | undefined {
  return o && typeof o === "object" ? ((o as Record<string, unknown>)[k] as T | undefined) : undefined;
}
export const num = (o: unknown, k: string): number | null => { const v = field(o, k); return typeof v === "number" ? v : null; };
export const str = (o: unknown, k: string): string | null => { const v = field(o, k); return typeof v === "string" ? v : null; };

/** One node shape for TreeTable, adapted from the contract's TreeNode (spending, income) and NetworthNode. */
export interface UiNode {
  key: string; label: string; level: string;
  value: number; share: number | null;
  delta: number | null; deltaPct: number | null;
  count: number | null;
  budgetUsed: number | null;
  filters: Record<string, string> | null;
  /** instrument key: opens the holding drawer */
  instrument: string | null;
  /** asset class, for the colour */
  cls: string | null;
  others: boolean;
  liability: boolean;
  children: UiNode[];
}

const strFilters = (f: Record<string, string | number> | null | undefined) =>
  f ? Object.fromEntries(Object.entries(f).map(([k, v]) => [k, String(v)])) : null;

export function fromTree(n: TreeNode, compare = "prev"): UiNode {
  const c = n.compare?.[compare] ?? null;
  return {
    key: n.key, label: n.label ?? n.key, level: n.level, value: n.value, share: n.share,
    delta: c ? c.delta : null, deltaPct: c ? c.delta_pct : null, count: n.count,
    budgetUsed: n.budget_used ?? null, filters: strFilters(n.filters), instrument: null, cls: null,
    others: !!n.others, liability: false, children: (n.children || []).map(x => fromTree(x, compare)),
  };
}

export function fromNetworth(n: NetworthNode, cls: string | null = null): UiNode {
  const level = n.level;
  const c = level === "class" ? n.label : cls;
  const drill = n.drill || {};
  const instrument = typeof drill.instrument === "string" ? drill.instrument : null;
  return {
    key: n.key, label: n.label, level, value: n.value,
    share: num(n, "share") ?? num(n, "share_total"),
    delta: n.gain ?? null, deltaPct: n.gain_pct ?? null, count: num(n, "count"),
    budgetUsed: null, filters: null, instrument: level === "instrument" ? instrument ?? n.key : null, cls: c,
    others: false, liability: !!field(n, "liability"), children: (n.children || []).map(x => fromNetworth(x, c)),
  };
}
