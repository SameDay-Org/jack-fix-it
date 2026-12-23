// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type PollerClock, startPoller } from "./poller";

const EVERY = 10_000;
const clock: PollerClock = {
  now: () => Date.now(),
  setTimeout: (run, ms) => window.setTimeout(run, ms),
  clearTimeout: (id) => window.clearTimeout(id),
};

/** A read whose answer the test holds until it releases (or fails) it. */
function heldReads() {
  const pending: { release: () => void; fail: () => void }[] = [];
  const read = vi.fn(
    () =>
      new Promise<void>((release, reject) => {
        pending.push({ release, fail: () => reject(new Error("read failed")) });
      }),
  );
  return { read, pending, last: () => pending.at(-1) };
}

const advance = (ms: number) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("the panel's poller (#835)", () => {
  it("reads a whole interval after the page was read, then an interval after each read settles", async () => {
    const { read, last } = heldReads();
    startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY - 1);
    expect(read).toHaveBeenCalledTimes(0);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(1);

    await advance(3_000);
    last()?.release();
    await advance(EVERY - 1);
    expect(read).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("counts the first read from when the page's data was read, when it is told: at once if overdue", async () => {
    const { read, last } = heldReads();
    await advance(60_000);
    startPoller({ read, everyMs: EVERY, visible: true, clock, readAt: clock.now() - 4000 });
    await advance(EVERY - 4000 - 1);
    expect(read).toHaveBeenCalledTimes(0);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(1);
    last()?.release();
    await advance(EVERY);
    expect(read).toHaveBeenCalledTimes(2);

    const late = heldReads();
    startPoller({
      read: late.read,
      everyMs: EVERY,
      visible: true,
      clock,
      readAt: clock.now() - 45_000,
    });
    await advance(0);
    expect(late.read).toHaveBeenCalledTimes(1);
  });

  it("never starts a read while one is in flight, however long its answer is held", async () => {
    const { read, last } = heldReads();
    startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY);
    expect(read).toHaveBeenCalledTimes(1);
    // Held across three more intervals: still the one read, no second one queued behind it.
    await advance(3 * EVERY + 5_000);
    expect(read).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);

    last()?.release();
    await advance(0);
    expect(read).toHaveBeenCalledTimes(1);
    // The next one is an interval after the late answer, not on the old ten-second grid.
    await advance(EVERY - 1);
    expect(read).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("settles a failed read too, and waits the longer interval the page asks for after it", async () => {
    const { read, last } = heldReads();
    const poller = startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY);
    last()?.fail();
    await advance(0);
    // The page rendered its error state and asks for a read every minute.
    poller.every(60_000);
    await advance(59_999);
    expect(read).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(2);

    // That read worked: back to every ten seconds after it.
    last()?.release();
    await advance(0);
    poller.every(EVERY);
    await advance(EVERY);
    expect(read).toHaveBeenCalledTimes(3);
  });

  it("settles a read that throws at once, and goes on", async () => {
    const read = vi.fn(() => {
      throw new Error("no router");
    });
    startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY);
    await advance(EVERY);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("starts no read while the page is hidden, and reads once shown if one is due", async () => {
    const { read } = heldReads();
    const poller = startPoller({ read, everyMs: EVERY, visible: false, clock });

    await advance(6 * EVERY);
    expect(read).toHaveBeenCalledTimes(0);
    poller.visibility(true);
    await advance(0);
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("shown again before the next read is due, waits for it: never sooner than the interval", async () => {
    const { read } = heldReads();
    const poller = startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(4_000);
    poller.visibility(false);
    await advance(2_000);
    poller.visibility(true);
    await advance(3_999);
    expect(read).toHaveBeenCalledTimes(0);
    await advance(1);
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("keeps one read in flight while the page flaps between hidden and shown", async () => {
    const { read, last } = heldReads();
    const poller = startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY);
    for (let flap = 0; flap < 20; flap++) {
      poller.visibility(false);
      await advance(700);
      poller.visibility(true);
      await advance(1_300);
    }
    expect(read).toHaveBeenCalledTimes(1);

    last()?.release();
    await advance(0);
    for (let flap = 0; flap < 4; flap++) {
      poller.visibility(false);
      poller.visibility(true);
      await advance(2_000);
    }
    // Eight seconds after the answer: the flapping brought the next read no closer.
    expect(read).toHaveBeenCalledTimes(1);
    await advance(2_000);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("hidden when a held answer lands: nothing until shown, then the read that is due", async () => {
    const { read, last } = heldReads();
    const poller = startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY);
    poller.visibility(false);
    last()?.release();
    await advance(5 * EVERY);
    expect(read).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);

    poller.visibility(true);
    await advance(0);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("stopped while an answer is held: the late answer schedules nothing, no timer is left", async () => {
    const { read, last } = heldReads();
    const poller = startPoller({ read, everyMs: EVERY, visible: true, clock });

    await advance(EVERY);
    poller.stop();
    last()?.release();
    poller.visibility(true);
    poller.every(5_000);
    await advance(10 * EVERY);
    expect(read).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
});
