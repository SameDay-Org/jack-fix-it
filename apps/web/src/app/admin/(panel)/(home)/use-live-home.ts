"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { BROWSER_CLOCK, startPoller } from "../queue/poller";

import { type HomeAnswer, readBoard } from "./home";
import { HOME_DATA_PATH } from "./live";

/** How the open board reads itself (the page gives it: config.ts, lib/session.ts). */
export type Reading = {
  /** Between two reads while the tab is shown and its reads succeed (HOME_REFRESH_SECONDS). */
  everyMs: number;
  /**
   * After a read that failed, and while the tab is hidden: the slowest the board reads
   * (HOME_REFRESH_MAX_SECONDS). Also how long a read may take before it is given up.
   */
  slowMs: number;
  /** The sign-in page: a read that ends there means the session is over. */
  signInPath: string;
  /**
   * The change of a temporary password (#857): a read that ends there means the browser is now
   * signed in with one (in another tab), and the panel is closed until it is changed.
   */
  changePath: string;
  /** The panel's "busy" page: a read that ends there met a renewal that did not answer in time. */
  busyPath: string;
};

/** A board to draw: one where at least one card the board knows answered. */
function drawable(answer: HomeAnswer | null): HomeAnswer | null {
  return answer !== null && readBoard(answer).state !== "unreadable" ? answer : null;
}

/** The handler writes the board as the API typed it; this only tells it from any other JSON. */
function isBoard(body: unknown): body is HomeAnswer {
  if (typeof body !== "object" || body === null) return false;
  return "version" in body && "me" in body && "cards" in body && Array.isArray(body.cards);
}

/**
 * What one read brought: the board; "ended" when the read was sent to the sign-in page (the
 * session is over) or to the change of a temporary password (the panel is closed until then);
 * "busy" when it was sent to the panel's "busy" page (the session could not be renewed just
 * now); null when it failed otherwise: the handler's fixed status, any other page, or a board no
 * card of which could be read.
 */
async function boardIn(
  response: Response,
  { signInPath, changePath, busyPath }: Pick<Reading, "signInPath" | "changePath" | "busyPath">,
): Promise<HomeAnswer | "ended" | "busy" | null> {
  if (!response.ok) return null;
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    const { pathname } = new URL(response.url, window.location.href);
    if (pathname === signInPath || pathname === changePath) return "ended";
    return pathname === busyPath ? "busy" : null;
  }
  const body: unknown = await response.json();
  return isBoard(body) ? drawable(body) : null;
}

/** When a board reached this tab: on the poller's clock, and on the reader's own (ms). */
type Arrival = { clock: number; wall: number };

/**
 * When each board the page handed over first reached this tab, by the board's own time stamp
 * (no board is kept). The browser's Back brings the page back as it first arrived, however
 * long ago: the reader must not take that board for one just read.
 */
const arrivals = new Map<string, Arrival>();
const ARRIVALS_KEPT = 20;

/** When this board first reached the tab: now, unless the page handed it over before. */
function arrivalOf(board: HomeAnswer | null): Arrival {
  const now = { clock: BROWSER_CLOCK.now(), wall: Date.now() };
  if (board === null) return now;
  const known = arrivals.get(board.generated_at);
  if (known !== undefined) return known;
  arrivals.set(board.generated_at, now);
  const oldest = arrivals.keys().next();
  if (arrivals.size > ARRIVALS_KEPT && !oldest.done) arrivals.delete(oldest.value);
  return now;
}

/** The open board as its reader has it. */
export type LiveHome = {
  /** The board to draw: the last one that could be read; null while none could. */
  answer: HomeAnswer | null;
  /**
   * When that board reached this tab (the reader's clock, in ms), when that was not just now:
   * the board of a page the browser brought back, until a read replaces it.
   */
  arrivedAt: number | undefined;
  /** The last read failed, or the browser is offline: the board on screen may be old. */
  failing: boolean;
};

/** The later of two boards by the API's own clock: an answer that lands late changes nothing. */
function later(last: HomeAnswer | null, next: HomeAnswer): HomeAnswer {
  return last !== null && Date.parse(last.generated_at) > Date.parse(next.generated_at)
    ? last
    : next;
}

/**
 * The home board, kept current in the browser (#778): the board the page read on the server,
 * then the board as `GET /admin/home/data` answers it. This is the board's only reader, on the
 * panel's one poller (`queue/poller.ts`): one request at a time, the next one only after the
 * last has settled, never a second timer (#790 Vault N4). The page is not read again for it.
 *
 * - Shown: every `everyMs`. Hidden: every `slowMs`, so the tab's title can say what waits in a
 *   tab left in the background. Shown again: at once if the last read is older than `everyMs`,
 *   else when it is, so a tab shown and hidden over and over reads no more often than one
 *   left open.
 * - A read that fails (no answer, the handler's 502, a board that cannot be drawn) keeps the
 *   last board on screen, and the next read comes `slowMs` later, shown or hidden: an API that
 *   is down is not asked every few seconds. A read with no answer after `slowMs` is given up.
 * - A read that ends at the panel's "busy" page fails like any other, but the next one comes
 *   `everyMs` later, shown or hidden, once: the session's renewal did not answer in time, and
 *   if the API did take it, the old token is only good for its short reuse grace (#152). A try
 *   at the slow pace would come after it and end the session (#844, Vault N1). A second busy
 *   answer in a row waits `slowMs` like any failure.
 * - Offline (the browser says so), nothing is asked: each read is one that failed. Back online,
 *   it reads at once if the last read is older than `everyMs`, else when it is.
 * - A read that ends at the sign-in page means the session is over: the page itself is read
 *   again (`router.refresh()`), and its own check takes the reader to the sign-in. The same for
 *   one that ends at the change of a temporary password (#857).
 * - When the page is read again (the error state's "Try again", the Home link, a change of
 *   language), its board is a read like any other: it is taken, and the reader starts over
 *   from it, a whole interval before its next read.
 * - When the browser's Back brings the page back as it first arrived, that board is as old as
 *   its first arrival: the first read is counted from then, so it comes at once, and until it
 *   succeeds the board says how old it is (`arrivedAt`).
 */
export function useLiveHome(
  initial: HomeAnswer | null,
  { everyMs, slowMs, signInPath, changePath, busyPath }: Reading,
): LiveHome {
  const router = useRouter();
  const [answer, setAnswer] = useState(() => drawable(initial));
  // Set when the page's board had reached this tab before: the browser brought the page back.
  const [broughtBack, setBroughtBack] = useState(
    () => arrivals.get(initial?.generated_at ?? "")?.wall,
  );
  // The page was read again: its board is taken as any read's is, unless it cannot be drawn.
  const [given, setGiven] = useState(initial);
  const [failing, setFailing] = useState(() => drawable(initial) === null);
  if (initial !== given) {
    setGiven(initial);
    setBroughtBack(undefined);
    const board = drawable(initial);
    setFailing(board === null);
    if (board !== null) setAnswer(later(answer, board));
  }

  useEffect(() => {
    // The reader starts (over) from the page's own read: a whole interval before its next one.
    const first = drawable(initial);
    let failed = first === null;
    let left = false;
    let request: AbortController | null = null;
    // When the handler was last asked (the page's own read at first): an offline turn asks
    // nothing, so it is not one.
    let askedAt = arrivalOf(first).clock;
    const slow = Math.max(everyMs, slowMs);
    // How many reads in a row ended at the busy page: after the first, one quick new try.
    let busy = 0;
    const wait = () => {
      if (busy === 1) return everyMs;
      return failed || document.visibilityState !== "visible" ? slow : everyMs;
    };

    /** One request to the handler: what it brought, null when it failed or was given up. */
    const ask = async () => {
      const mine = new AbortController();
      request = mine;
      const deadline = window.setTimeout(() => mine.abort(), slow);
      try {
        const response = await fetch(HOME_DATA_PATH, { cache: "no-store", signal: mine.signal });
        return await boardIn(response, { signInPath, changePath, busyPath });
      } catch {
        return null; // no answer, an answer cut short or given up, or not JSON after all
      } finally {
        window.clearTimeout(deadline);
        askedAt = BROWSER_CLOCK.now();
      }
    };

    const read = async () => {
      // Offline, nothing is asked: it is a read that failed, and the next try is a slow one.
      const asked = navigator.onLine;
      const next = asked ? await ask() : null;
      if (left) return;
      // A turn that asked nothing is not the quick try: that one is still owed.
      if (asked) busy = next === "busy" ? busy + 1 : 0;
      failed = next === null || next === "ended" || next === "busy";
      setFailing(failed);
      if (next === "ended") router.refresh();
      else if (next !== null && next !== "busy") setAnswer((last) => later(last, next));
      poller.every(wait());
    };

    // The poller is never told the tab is hidden: a hidden tab reads too, only slower.
    const poller = startPoller({
      read,
      everyMs: wait(),
      visible: true,
      clock: BROWSER_CLOCK,
      readAt: arrivalOf(first).clock,
    });
    const onVisibility = () => poller.every(wait());
    // Back online is a reason to ask again without waiting out the slow interval: at once when
    // the handler was last asked an interval ago or more (the read puts the interval back when
    // it ends), else when that interval is up. Never sooner than an interval after the last
    // request, so going on and off over and over makes no burst.
    const onOnline = () => {
      failed = false;
      poller.every(BROWSER_CLOCK.now() - askedAt >= wait() ? 0 : wait());
    };
    // Offline is said at once. The pace is left alone: the next turn asks nothing, and slows
    // the reader as any failed read does.
    const onOffline = () => setFailing(true);
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      left = true;
      poller.stop();
      request?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [initial, router, everyMs, slowMs, signInPath, changePath, busyPath]);

  return {
    answer,
    arrivedAt: answer !== null && answer === given ? broughtBack : undefined,
    failing,
  };
}
