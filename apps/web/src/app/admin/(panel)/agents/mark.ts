import { AGENTS_PATH } from "./agents";

/**
 * How far this browser's requests for a list of the staff have come (#726): each request carries
 * the mark, and the page hands it back with the list. One that has a mark was asked for after it was
 * set, whenever it is drawn. A cookie of the pages with such a list alone, the team's and a
 * request's: a number, no secret, gone with the browser.
 */
export const MARK_COOKIE = "jfi_agents_mark";

/** The mark that a request carried; 0 for none, which is older than any doubt. */
export function markOf(cookie: string | undefined): number {
  return cookie && /^\d{1,15}$/.test(cookie) ? Number(cookie) : 0;
}

/**
 * Marks the requests for the pages under `path`, the one that is open, from here on: higher than
 * any before, whatever the browser's clock says.
 */
export function markRequests(path: string = AGENTS_PATH): number {
  const last = new RegExp(`(?:^|; )${MARK_COOKIE}=([^;]*)`).exec(document.cookie)?.[1];
  const mark = Math.max(Date.now(), markOf(last) + 1);
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${MARK_COOKIE}=${mark}; Path=${path}; SameSite=Lax${secure}`;
  return mark;
}
