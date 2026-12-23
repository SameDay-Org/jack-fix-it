"use client";

import { useEffect, useRef } from "react";

import { prefersReducedMotion } from "@/components/panel/count";

import { BLINK_MS } from "./live";

/** What this wrote in the tab last, and the last version of the board it showed. */
type Own = { wrote: string | null; version: string | null };

/**
 * Writes the tab's title, if the tab still holds this page's own: the plain one, or what was
 * written here last. During a navigation the tab may already hold the next page's title, which
 * is not this page's to change; and a page that has no title yet gets none made for it.
 */
function write(text: string, plain: string, own: Own): void {
  if (document.title !== plain && document.title !== own.wrote) return;
  if (document.title !== text) document.title = text;
  own.wrote = text;
}

/**
 * What waits, in the tab's title: "(7) John Got It Operations" (#778 AC4), for a member of
 * staff who keeps the panel in another tab. It is written in the browser from the board the
 * page already holds: it starts no read of its own, and the server's title stays plain (the
 * board's one read is its only source, #790 Vault N4). It adds a number, never a name. The
 * plain title is back when nothing waits, when the board cannot say, and when the board leaves.
 *
 * When another version of the board arrives while the tab is hidden, the count leaves the title
 * for a second and comes back: one blink, no sound, no permission asked; none under Reduce
 * Motion, and it ends at once if the tab is shown.
 *
 * The framework writes the page's plain title again each time the page is read again (measured
 * in the browser, Next 16), so the title is watched and the count put back as it does.
 */
export function TitleCount({
  title,
  count,
  version,
}: {
  /** The page's own title, as the server wrote it. */
  title: string;
  /** What waits on the board; null when the board could not be read. */
  count: number | null;
  /** The board's version (#777); null when the board could not be read. */
  version: string | null;
}) {
  const wanted = count !== null && count > 0 ? `(${count}) ${title}` : title;
  // The first version is not news: the reader has just opened the board.
  const own = useRef<Own>({ wrote: null, version });

  useEffect(() => {
    const mine = own.current;
    const news = version !== null && mine.version !== null && version !== mine.version;
    // A read that failed (null) is not a version: the board that comes back is compared with
    // the last one that was shown.
    if (version !== null) mine.version = version;
    // The title is not CSS: the kit's own check stands in for panel.css's Reduce Motion rule.
    const blinks = news && document.visibilityState === "hidden" && !prefersReducedMotion();
    // What the tab says now: during a blink, the plain title for a second.
    let text = blinks ? title : wanted;
    const put = () => write(text, title, mine);
    const show = () => {
      window.clearTimeout(timer);
      text = wanted;
      put();
    };
    const timer = blinks ? window.setTimeout(show, BLINK_MS) : undefined;
    const onShown = () => {
      if (document.visibilityState === "visible") show();
    };
    put();
    const rewritten = new MutationObserver(put);
    rewritten.observe(document.head, { subtree: true, childList: true, characterData: true });
    document.addEventListener("visibilitychange", onShown);
    return () => {
      window.clearTimeout(timer);
      rewritten.disconnect();
      document.removeEventListener("visibilitychange", onShown);
    };
  }, [title, wanted, version]);

  useEffect(() => {
    const mine = own.current;
    return () => write(title, title, mine);
  }, [title]);

  return null;
}
