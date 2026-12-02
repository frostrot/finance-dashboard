import { href } from "./url";

/** Route for an API `link` object (Attention.link, metric drills): {page, account?, class?, instrument?, month?, ...filters}. */
export function linkHref(link: Record<string, unknown> | null | undefined): string | undefined {
  if (!link) return undefined;
  const s = (k: string) => (typeof link[k] === "string" || typeof link[k] === "number" ? String(link[k]) : undefined);
  switch (s("page")) {
    case "accounts": return s("account") ? `/accounts/${encodeURIComponent(s("account")!)}` : "/accounts";
    case "investments": return href("/investments", { class: s("class"), platform: s("platform"), holding: s("instrument") });
    case "cashflow": return href("/cashflow", { month: s("month"), category: s("category"), merchant: s("merchant"), account: s("account") });
    case "activity": {
      const { page: _p, ...rest } = link;
      return href("/activity", Object.fromEntries(Object.entries(rest).map(([k, v]) => [k, v == null ? undefined : String(v)])));
    }
    case "health": case "system": return "/health";
    default: return s("account") ? `/accounts/${encodeURIComponent(s("account")!)}` : undefined;
  }
}
