import { AGENTS_PATH } from "./agents";

/**
 * How far this browser's requests for the team's list have come (#726): each request carries the
 * mark, and the page hands it back with the list. One that has a mark was asked for after it was
 * set, whenever it is drawn. A cookie of that page alone: a number, no secret, gone with the browser.
 */
export const MARK_COOKIE = "jfi_agents_mark";

/** The mark that a request carried; 0 for none, which is older than any doubt. */
export function markOf(cookie: string | undefined): number {
  return cookie && /^\d{1,15}$/.test(cookie) ? Number(cookie) : 0;
}

/** Marks the requests from here on, higher than any before, whatever the browser's clock says. */
export function markRequests(): number {
  const last = new RegExp(`(?:^|; )${MARK_COOKIE}=([^;]*)`).exec(document.cookie)?.[1];
  const mark = Math.max(Date.now(), markOf(last) + 1);
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${MARK_COOKIE}=${mark}; Path=${AGENTS_PATH}; SameSite=Lax${secure}`;
  return mark;
}
