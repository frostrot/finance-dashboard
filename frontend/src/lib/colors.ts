// Asset class -> fixed categorical slot. Colour follows the entity, never its rank (docs/DESIGN.md).
// One distinct hue per asset class (user decision, 2026-12-01): no shared colours, no family shading.
// The 11 slots are validated in this order (the stacking order) for colour-vision deficiency and contrast in both
// themes; bands also carry direct labels and a legend in the same order.
const SLOT: Record<string, number> = {
  "Mutual Funds": 1, "Stocks": 2, "US Stocks": 3, "Crypto": 4, "Gold": 5,
  "PPF": 6, "EPF": 7, "NPS": 8, "Unlisted": 9, "P2P Lending": 10, "Cash": 11,
};
export const CLASS_ORDER = ["Mutual Funds", "Stocks", "US Stocks", "Crypto", "Gold", "PPF", "EPF", "NPS", "Unlisted", "P2P Lending", "Cash"];
export const classColor = (k: string) => (SLOT[k] ? `var(--s${SLOT[k]})` : "var(--ink-3)");
export const classRank = (k: string) => { const i = CLASS_ORDER.indexOf(k); return i < 0 ? 99 : i; };
export const SERIES = { income: "var(--s3)", spend: "var(--s2)", invested: "var(--s1)" } as const;
