// History-API navigation for the two pages of the app ("/" chat, "/ops" operations).
import { useEffect, useState } from "react";

const NAVIGATE = "dgmarket:navigate";
export function navigate(to: string): void {
  if (window.location.pathname + window.location.search === to) return;
  window.history.pushState(null, "", to);
  window.dispatchEvent(new Event(NAVIGATE));
}

/** Current pathname; re-renders on Link navigation and on Back/Forward. */
export function usePathname(): string {
  const [path, setPath] = useState(() => window.location.pathname);
  useEffect(() => {
    const update = () => setPath(window.location.pathname);
    window.addEventListener(NAVIGATE, update);
    window.addEventListener("popstate", update);
    return () => {
      window.removeEventListener(NAVIGATE, update);
      window.removeEventListener("popstate", update);
    };
  }, []);
  return path;
}
