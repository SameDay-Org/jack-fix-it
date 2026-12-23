"use client";

import { useEffect, useRef, useState } from "react";

import { BROWSER_CLOCK } from "../queue/poller";

import { ANNOUNCE_MS } from "./live";

/**
 * What waits, said to a screen reader when it changes (#778): one polite live region, in the
 * page from the start and empty until the sentence changes (what the page says as it opens is
 * not news). At most one sentence per ANNOUNCE_MS: when changes come closer together than
 * that, the last one is said once the time is up, and a sentence that changed back is not said.
 */
export function Announce({ text }: { text: string | undefined }) {
  const [said, setSaid] = useState("");
  const heard = useRef(text);
  const saidAt = useRef(Number.NEGATIVE_INFINITY);

  useEffect(() => {
    if (text === heard.current) return;
    const wait = Math.max(0, saidAt.current + ANNOUNCE_MS - BROWSER_CLOCK.now());
    const timer = window.setTimeout(() => {
      heard.current = text;
      saidAt.current = BROWSER_CLOCK.now();
      setSaid(text ?? "");
    }, wait);
    return () => window.clearTimeout(timer);
  }, [text]);

  return (
    <p role="status" className="sr-only">
      {said}
    </p>
  );
}
