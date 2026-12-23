"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, useTransition } from "react";

import { type Poller, type PollerClock, startPoller } from "./poller";

// performance.now(), not Date.now(): the wait is not stretched when the system clock is set
// back (a time sync, a change by hand).
const BROWSER_CLOCK: PollerClock = {
  now: () => performance.now(),
  setTimeout: (run, ms) => window.setTimeout(run, ms),
  clearTimeout: (id) => window.clearTimeout(id),
};

/**
 * Reads the page's data again while the tab is visible, one read at a time: the next read
 * starts `everyMs` after the last one has settled, never while one is in flight (#835), so a
 * slow answer is never overtaken by a newer one, and reads do not pile up. `router.refresh()`
 * re-renders the server components and keeps the client state (the filters being typed, the
 * scroll position, the running timers), so the page updates without a flash. A hidden tab
 * starts no read; shown again, it reads when the next read is due. Used by every page of the
 * panel that reads itself again (the queue, the home).
 */
export function AutoRefresh({ everyMs }: { everyMs: number }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  // The number of the last read React has committed. It is set in the same transition as the
  // refresh, so it reaches the page only with the refresh's answer: then that read has settled.
  const [committed, setCommitted] = useState(0);
  const started = useRef(0);
  const waiting = useRef<{ read: number; settle: () => void } | null>(null);
  const poller = useRef<Poller | null>(null);
  const firstEvery = useRef(everyMs);

  useEffect(() => {
    const current = startPoller({
      everyMs: firstEvery.current,
      visible: document.visibilityState === "visible",
      clock: BROWSER_CLOCK,
      read: () =>
        new Promise<void>((settle) => {
          started.current += 1;
          const read = started.current;
          waiting.current = { read, settle };
          startTransition(() => {
            setCommitted(read);
            router.refresh();
          });
        }),
    });
    poller.current = current;
    const onVisibility = () => current.visibility(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      current.stop();
      poller.current = null;
      waiting.current = null;
    };
  }, [router]);

  // After a failed read the page asks for a longer interval; the poller keeps its one read.
  useEffect(() => {
    firstEvery.current = everyMs;
    poller.current?.every(everyMs);
  }, [everyMs]);

  useEffect(() => {
    const read = waiting.current;
    if (pending || read === null || committed !== read.read) return;
    waiting.current = null;
    read.settle();
  }, [pending, committed]);

  return null;
}
