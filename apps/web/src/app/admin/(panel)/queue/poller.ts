/** The clock a poller runs on: the browser's monotonic one, or a test's fake one. */
export type PollerClock = {
  now: () => number;
  setTimeout: (run: () => void, ms: number) => number;
  clearTimeout: (id: number) => void;
};

/**
 * The browser's own clock. performance.now(), not Date.now(): the wait is not stretched when
 * the system clock is set back (a time sync, a change by hand).
 */
export const BROWSER_CLOCK: PollerClock = {
  now: () => performance.now(),
  setTimeout: (run, ms) => window.setTimeout(run, ms),
  clearTimeout: (id) => window.clearTimeout(id),
};

export type Poller = {
  /** The page was shown or hidden: a hidden page starts no read. */
  visibility: (visible: boolean) => void;
  /** The time between a read's end and the next read's start (longer after a failed read). */
  every: (ms: number) => void;
  /** For good: no read starts after this, and a read still in flight schedules nothing. */
  stop: () => void;
};

/**
 * Reads a page's data again, one read at a time (#835): the next read is scheduled only once
 * the last one has settled (its answer applied, or failed), `everyMs` after it; never while one
 * is in flight, however slow, so answers cannot overlap or land out of order. A hidden page
 * starts no read; shown again, it reads when the next read is due (at once if it is overdue),
 * never sooner. `read` settles when its answer is on the page. `readAt` is when the page's data
 * was read, on the poller's clock, when that was not just now (a page the browser brought back
 * from its history): the first read is counted from then, at once if it is overdue.
 */
export function startPoller({
  read,
  everyMs,
  visible,
  clock,
  readAt,
}: {
  read: () => Promise<void>;
  everyMs: number;
  visible: boolean;
  clock: PollerClock;
  readAt?: number;
}): Poller {
  let cadence = everyMs;
  let shown = visible;
  let inFlight = false;
  let stopped = false;
  let timer: number | null = null;
  // The page was just read (unless `readAt` says when): the first read again is a whole
  // interval away from that.
  let settledAt = readAt ?? clock.now();
  // Which run of the poller a read belongs to: a read that settles after stop() is ignored, so
  // a late answer can never restart polling. (stop() is for good, so `stopped` already holds
  // this; the number keeps it true if the poller is ever made to start again.)
  let generation = 0;

  const cancel = () => {
    if (timer !== null) clock.clearTimeout(timer);
    timer = null;
  };

  const schedule = () => {
    cancel();
    if (stopped || !shown || inFlight) return;
    timer = clock.setTimeout(fire, Math.max(0, settledAt + cadence - clock.now()));
  };

  const fire = () => {
    timer = null;
    if (stopped || !shown || inFlight) return;
    inFlight = true;
    const mine = generation;
    const settle = () => {
      if (mine !== generation) return;
      inFlight = false;
      settledAt = clock.now();
      schedule();
    };
    // A read that throws or fails settles too: the next read still comes, after the interval.
    Promise.resolve().then(read).then(settle, settle);
  };

  schedule();

  return {
    visibility(next) {
      shown = next;
      if (shown) schedule();
      else cancel();
    },
    every(ms) {
      if (ms === cadence) return;
      cadence = ms;
      schedule();
    },
    stop() {
      stopped = true;
      generation += 1;
      cancel();
    },
  };
}
