import { useCallback } from "react";
import { useLocation, useSearch } from "wouter";

/** Read and write query-string state, so every filter is shareable and the back button undoes it. */
export function useQuery(): [Record<string, string>, (patch: Record<string, string | null | undefined>, opts?: { replace?: boolean; path?: string }) => void] {
  const search = useSearch();
  const [loc, navigate] = useLocation();
  const q = Object.fromEntries(new URLSearchParams(search));
  const set = useCallback((patch: Record<string, string | null | undefined>, opts: { replace?: boolean; path?: string } = {}) => {
    const p = new URLSearchParams(opts.path ? "" : search);
    for (const [k, v] of Object.entries(patch)) (v == null || v === "") ? p.delete(k) : p.set(k, v);
    const s = p.toString();
    navigate((opts.path ?? loc) + (s ? `?${s}` : ""), { replace: opts.replace });
  }, [search, loc, navigate]);
  return [q, set];
}

export function href(path: string, q: Record<string, string | null | undefined> = {}) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) if (v) p.set(k, v);
  const s = p.toString();
  return path + (s ? `?${s}` : "");
}
