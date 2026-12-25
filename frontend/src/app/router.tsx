/** A tiny history-based router (three routes do not need a library). The backend serves index.html for every path. */
import { type AnchorHTMLAttributes, type MouseEvent, type ReactNode, useSyncExternalStore } from "react";

const listeners = new Set<() => void>();

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  window.addEventListener("popstate", cb);
  return () => { listeners.delete(cb); window.removeEventListener("popstate", cb); };
}

export function navigate(path: string, opts: { replace?: boolean } = {}): void {
  if (opts.replace) window.history.replaceState({}, "", path);
  else window.history.pushState({}, "", path);
  listeners.forEach((l) => l());
  window.scrollTo?.(0, 0);
}

export const usePath = (): string => useSyncExternalStore(subscribe, () => window.location.pathname, () => "/");

export type Route =
  | { name: "home" }
  | { name: "scan"; id: string }
  | { name: "mobile" }
  | { name: "notfound" };

export function matchRoute(path: string): Route {
  const clean = path.replace(/\/+$/, "") || "/";
  if (clean === "/") return { name: "home" };
  if (clean === "/mobile") return { name: "mobile" };
  const m = /^\/scan\/([0-9a-fA-F-]{36})$/.exec(clean);
  if (m) return { name: "scan", id: (m[1] as string).toLowerCase() };
  return { name: "notfound" };
}

export function Link({ href, children, onClick, ...rest }: AnchorHTMLAttributes<HTMLAnchorElement> & { href: string; children: ReactNode }) {
  const handle = (e: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(e);
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || rest.target === "_blank") return;
    e.preventDefault();
    navigate(href);
  };
  return <a href={href} onClick={handle} {...rest}>{children}</a>;
}
