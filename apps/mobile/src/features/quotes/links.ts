import { useCallback } from "react";

import { handleStripeReturn, isStripeReturn } from "@/features/payments/stripeReturn";
import { isPayoutsReturn, payoutsReturnRoute } from "@/features/payouts/links";

import { isUuid, profileHref, useLinkParam } from "./navigation";

// The app's own scheme (`scheme` in app.config.ts): a native build hands the whole URL over, and
// what follows `://` is the path, its first segment included.
const APP_SCHEME = "jackfixit://";
// Expo Go: its host, then the path after `/--/`.
const EXPO_GO = /^exps?:\/\/[^/?#]*\/--\//;

/**
 * The path of a link the app routes, after its prefix (kept as it came): the app's scheme, Expo
 * Go's host and `/--/`, or the leading slash. Null for anything else, `https://host/…` included:
 * the app has no web links, and a host is never read as a path segment.
 */
function splitPrefix(url: string): { prefix: string; rest: string } | null {
  const expoGo = EXPO_GO.exec(url)?.[0];
  const prefix = url.startsWith(APP_SCHEME)
    ? APP_SCHEME
    : (expoGo ?? (url.startsWith("/") && !url.startsWith("//") ? "/" : null));
  return prefix === null ? null : { prefix, rest: url.slice(prefix.length) };
}

/** The path's segments, without its query or fragment; one trailing slash is dropped. */
function segmentsOf(rest: string): string[] {
  const end = rest.search(/[?#]/);
  const segments = (end === -1 ? rest : rest.slice(0, end)).split("/");
  if (segments.length > 1 && segments.at(-1) === "") segments.pop();
  return segments;
}

/**
 * The request and quote of a link to a pro's profile: exactly `requests/<uuid>/quotes/<uuid>/pro`
 * (a trailing slash, a query or a fragment allowed), each id a UUID after one decode. Null for
 * anything else: another path, an extra segment, a delimiter or a dot segment in an id, a double
 * encoding, a malformed escape (which throws).
 */
function profileLink(rest: string): { requestId: string; quoteId: string } | null {
  const segments = segmentsOf(rest);
  if (segments.length !== 5) return null;
  const [requests, rawRequestId, quotes, rawQuoteId, pro] = segments;
  if (requests !== "requests" || quotes !== "quotes" || pro !== "pro") return null;
  const requestId = decodeURIComponent(rawRequestId);
  const quoteId = decodeURIComponent(rawQuoteId);
  return isUuid(requestId) && isUuid(quoteId) ? { requestId, quoteId } : null;
}

/**
 * The conversation of a link to a pro's live chat (#741): exactly `support/chats/<uuid>`, under the
 * same rules as `profileLink`. Null for anything else.
 */
function supportChatLink(rest: string): string | null {
  const segments = segmentsOf(rest);
  if (segments.length !== 3) return null;
  const [support, chats, rawChatId] = segments;
  if (support !== "support" || chats !== "chats") return null;
  const chatId = decodeURIComponent(rawChatId);
  return isUuid(chatId) ? chatId : null;
}

/**
 * Where a link that reaches the running app lands (`+native-intent`). Expo Router applies a
 * layout's anchor to the app's initial URL only, so a link to a pro's profile would open it over
 * whatever is on screen, with no comparison under it: Back would leave the request. The link
 * lands on the comparison with `profile=<quoteId>` instead, and the comparison opens the profile
 * over itself (`useProfileFromLink`), the same stack a card's tap builds. A link to a live chat
 * (#741) lands on the conversations with `chat=<id>` for the same reason. The initial URL keeps
 * the anchor and passes through, like every other input, exactly as it came. A bank's 3-D Secure
 * return (`stripe-redirect`, #59) goes to Stripe's sheet and nowhere in the router: a running app
 * stays where it is (an empty path is ignored), a cold start opens the app's root. The return
 * from Stripe's payout setup (`payouts?result=…`, #277) opens the payout screen, whether the app
 * was running or not: there the status is asked for again. Never throws:
 * a throw here would drop the link.
 */
export function redirectSystemPath({ path, initial }: { path: string; initial: boolean }): string {
  try {
    const split = splitPrefix(path);
    if (split && isStripeReturn(split.rest)) {
      handleStripeReturn(path);
      return initial ? split.prefix : "";
    }
    if (split && isPayoutsReturn(split.rest)) {
      return `${split.prefix}${payoutsReturnRoute(split.rest)}`;
    }
    if (initial || !split) return path;
    const chatId = supportChatLink(split.rest);
    if (chatId !== null) return `${split.prefix}support/chats?chat=${encodeURIComponent(chatId)}`;
    const link = profileLink(split.rest);
    if (!link) return path;
    const requestId = encodeURIComponent(link.requestId);
    return `${split.prefix}requests/${requestId}?profile=${encodeURIComponent(link.quoteId)}`;
  } catch {
    return path;
  }
}

/**
 * Opens the pro's profile over the comparison when a link asked for it (`?profile=<quoteId>`,
 * see `redirectSystemPath`), once per link (`useLinkParam`). Only one `profile` that is a UUID,
 * on a request id that is one, opens anything; any other value (repeated, empty, a dot segment,
 * an escape) opens nothing.
 */
export function useProfileFromLink(requestId: string): void {
  const open = useCallback(
    (profile: unknown) =>
      isUuid(profile) && isUuid(requestId) ? profileHref(requestId, profile) : null,
    [requestId],
  );
  useLinkParam("profile", open);
}
