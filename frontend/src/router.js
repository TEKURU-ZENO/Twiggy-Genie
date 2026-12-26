import { useEffect, useState } from "react";

// Three pages (/, /order, /signin) don't need a routing library. Vercel serves index.html for every path.
export function go(path) {
  window.history.pushState(null, "", path);
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.scrollTo(0, 0);
}

export function usePath() {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const update = () => setPath(window.location.pathname);
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  return path.replace(/\/+$/, "") || "/";
}

// Props for an in-app link that still works with middle-click and "open in new tab".
export const linkTo = (path) => ({
  href: path,
  onClick: (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    go(path);
  },
});

// A request written on the home page waits here until the diner is signed in.
const KEY = "twiggy_first_order";
export const saveRequest = (text) => sessionStorage.setItem(KEY, text);
export const savedRequest = () => sessionStorage.getItem(KEY) || "";
export const clearRequest = () => sessionStorage.removeItem(KEY);
