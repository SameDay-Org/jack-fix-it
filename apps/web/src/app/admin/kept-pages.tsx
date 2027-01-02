"use client";

import { useEffect } from "react";

import { READER_COOKIE } from "@/lib/reader";

/** The sign-in that the pages kept by the router were read in; null when none may be shown again. */
let readIn: string | null = null;

/** The sign-in this browser has now. An empty cookie is none. */
function signedIn(): string | null {
  return new RegExp(`(?:^|; )${READER_COOKIE}=([^;]+)`).exec(document.cookie)?.[1] ?? null;
}

/**
 * Back or Forward, before the router hears of it: the address is already the one gone to. An entry
 * with no state is none of the router's (a jump inside the page, as "Skip to content" makes one):
 * it draws nothing for it.
 */
function onTraverse(event: PopStateEvent): void {
  if (event.state === null) return;
  if (!/^\/admin(?:\/|$)/.test(window.location.pathname)) return;
  if (readIn !== null && readIn === signedIn()) return;
  event.stopImmediatePropagation();
  window.location.reload();
}

/**
 * The one rule for the pages that the browser's router keeps, for the whole panel (#1017). Going
 * back draws a kept page with no request, so it is shown only to the sign-in it was read in, and
 * only until a page said that something is not the reader's to see (`DropKeptPages`). Else the
 * address is loaded from the server, like one that was typed, and the kept page is never drawn: also
 * when the cookie is missing, and once the panel was left for a page outside it. In the layout above
 * the sign-in and the change of a temporary password, which the same tab may be at by then.
 */
export function KeptPages({ reader }: { reader: string | null }) {
  useEffect(() => {
    // The layout is drawn again only with everything else: what the router kept before is gone.
    readIn = reader;
    // Never taken away: a page outside the panel can have panel pages behind it. In the capture
    // phase, which comes before the router's own listener.
    window.addEventListener("popstate", onTraverse, true);
    return () => {
      readIn = null;
    };
  }, [reader]);
  return null;
}

/**
 * For a page that says that what it is for is not the reader's to see, or not there any more: no
 * page that was read before it is shown again without asking the server.
 */
export function DropKeptPages() {
  useEffect(() => {
    readIn = null;
  }, []);
  return null;
}
