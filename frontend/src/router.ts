// A tiny history-API router: the path picks the page, the query string holds page state,
// so every view (a file at a line, a search, a graph) is a shareable link.
import { useEffect, useState } from "react";

export function navigate(to: string, replace = false) {
  if (to === location.pathname + location.search) return;
  if (replace) history.replaceState(null, "", to);
  else history.pushState(null, "", to);
  window.dispatchEvent(new Event("codeatlas:navigate"));
  if (!replace) window.scrollTo(0, 0);
}

export function useLocation() {
  const [loc, setLoc] = useState({ path: location.pathname, search: location.search });
  useEffect(() => {
    const on = () => setLoc({ path: location.pathname, search: location.search });
    window.addEventListener("popstate", on);
    window.addEventListener("codeatlas:navigate", on);
    return () => {
      window.removeEventListener("popstate", on);
      window.removeEventListener("codeatlas:navigate", on);
    };
  }, []);
  return loc;
}

export function useQuery(): URLSearchParams {
  const { search } = useLocation();
  return new URLSearchParams(search);
}

export function setQuery(updates: Record<string, string | number | null | undefined>, replace = true) {
  const p = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(updates)) {
    if (v === null || v === undefined || v === "") p.delete(k);
    else p.set(k, String(v));
  }
  const s = p.toString();
  navigate(location.pathname + (s ? `?${s}` : ""), replace);
}
