// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const router = vi.hoisted(() => ({ refresh: vi.fn<() => void>() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

import { homeRefreshMs } from "./config";
import type { HomeAnswer } from "./home";
import { answer, card, failed, item, NOW } from "./home-test-helpers";
import { type Reading, useLiveHome } from "./use-live-home";

const EVERY = 10_000;
const SLOW = 60_000;
const READING: Reading = {
  everyMs: EVERY,
  slowMs: SLOW,
  signInPath: "/admin/login",
  changePath: "/admin/change-password",
  busyPath: "/admin/session/busy",
};
/** The busy page as a read is sent to it: with where to go back to. */
const BUSY = "/admin/session/busy?next=%2Fadmin%2Fhome%2Fdata";
/** How the board under test reads: READING unless a test says otherwise. */
let reading = READING;

/** A request the test holds until it answers it: what the reader sent, and its way out. */
type Held = {
  answer: (response: Response) => void;
  fail: (error: Error) => void;
  signal: AbortSignal;
};
const fetchMock = vi.fn<typeof fetch>();
let held: Held[] = [];
let root: Root | null = null;
let host: HTMLDivElement;

/** Each test's boards have times of their own: the reader remembers when a board first arrived. */
let epoch = NOW.getTime();
/** The board at a version, one ticket waiting, read `later` seconds on. */
const board = (version: string, later = 0): HomeAnswer => ({
  ...answer([card("support_open", { items: [item("t1")] })]),
  version,
  generated_at: new Date(epoch + later * 1000).toISOString(),
});
const data = (version: string) => Response.json(board(version));
/** A page the read was sent on to, as fetch reports one: its address, and no JSON. */
function pageAt(path: string): Response {
  const page = new Response("<!doctype html>", {
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
  Object.defineProperty(page, "url", { value: `${window.location.origin}${path}` });
  return page;
}

function Probe({ initial }: { initial: HomeAnswer | null }) {
  const { answer: shown, arrivedAt, failing } = useLiveHome(initial, reading);
  return createElement(
    "p",
    { "data-arrived": arrivedAt, "data-failing": failing },
    shown ? shown.version : "no board",
  );
}

const open = (initial: HomeAnswer | null = board("v1")) =>
  act(async () => root?.render(createElement(Probe, { initial })));
const leave = () =>
  act(async () => {
    root?.unmount();
    root = null;
  });
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const reads = () => fetchMock.mock.calls.length;
const shown = () => host.textContent;
/** When the board on screen reached the tab, if the reader says it was not just now. */
const arrived = () => host.querySelector("p")?.getAttribute("data-arrived") ?? null;
/** Answers the request in flight, and lets the reader take the answer in. */
const answerWith = (response: Response) =>
  act(async () => {
    held.shift()?.answer(response);
    await vi.advanceTimersByTimeAsync(0);
  });
const failWith = (error: Error) =>
  act(async () => {
    held.shift()?.fail(error);
    await vi.advanceTimersByTimeAsync(0);
  });
const visibility = (state: "visible" | "hidden") =>
  act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: state });
    document.dispatchEvent(new Event("visibilitychange"));
  });
/** Whether the reader says its reads are failing: what shows may be old. */
const failing = () => host.querySelector("p")?.getAttribute("data-failing") === "true";
/** The browser going offline, or coming back: what it says, and the event it sends. */
let onLine = vi.spyOn(navigator, "onLine", "get");
const network = (on: boolean) =>
  act(async () => {
    onLine.mockReturnValue(on);
    window.dispatchEvent(new Event(on ? "online" : "offline"));
  });
/** Hidden and shown again, `times` over, 200 ms each time. */
async function flap(times: number): Promise<void> {
  for (let turn = 0; turn < times; turn += 1) {
    await visibility("hidden");
    await advance(100);
    await visibility("visible");
    await advance(100);
  }
}

beforeEach(async () => {
  vi.useFakeTimers();
  reading = READING;
  epoch += 3_600_000;
  held = [];
  fetchMock.mockImplementation(
    (_input, init) =>
      new Promise<Response>((resolve, reject) => {
        const signal = init?.signal ?? new AbortController().signal;
        // A request given up fails, as a browser's does.
        signal.addEventListener("abort", () => reject(new DOMException("given up", "AbortError")));
        held.push({ answer: resolve, fail: reject, signal });
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  onLine = vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
  await visibility("visible");
  host = document.createElement("div");
  root = createRoot(host);
});

afterEach(async () => {
  await leave();
  onLine.mockRestore();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  fetchMock.mockReset();
  router.refresh.mockReset();
  vi.useRealTimers();
});

describe("the open board's reader (#778)", () => {
  it("reads every 10 s while the tab is shown: one request to the panel's own handler, never the page", async () => {
    await open();
    expect(shown()).toBe("v1");
    await advance(EVERY - 1);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);
    expect(fetchMock.mock.calls[0]).toEqual([
      "/admin/home/data",
      { cache: "no-store", signal: expect.any(AbortSignal) },
    ]);

    await answerWith(data("v2"));
    expect(shown()).toBe("v2");
    await advance(EVERY - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
    expect(router.refresh).not.toHaveBeenCalled();
  });

  it("never starts a read while one is in flight, shown or hidden", async () => {
    await open();
    await advance(EVERY);
    await advance(4 * EVERY);
    expect(reads()).toBe(1);
    await answerWith(data("v2"));
    await advance(EVERY);
    expect(reads()).toBe(2);

    await visibility("hidden");
    await advance(SLOW - 1000);
    expect(reads()).toBe(2);
  });

  it("hidden: one read per 60 s on the same poller, and the board it brings is taken", async () => {
    await open();
    await visibility("hidden");
    await advance(SLOW - 1);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);

    await answerWith(data("v2"));
    expect(shown()).toBe("v2");
    await advance(SLOW - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
    expect(router.refresh).not.toHaveBeenCalled();
  });

  it("shown again: reads at once when the last read is older than 10 s, then every 10 s", async () => {
    await open();
    await visibility("hidden");
    await advance(25_000);
    expect(reads()).toBe(0);

    await visibility("visible");
    await advance(0);
    expect(reads()).toBe(1);
    await answerWith(data("v2"));
    await advance(EVERY - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("shown again sooner than 10 s after the last read: waits for the 10 s, never sooner", async () => {
    await open();
    await visibility("hidden");
    await advance(4000);
    await visibility("visible");
    await advance(5999);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);
  });

  it("a tab hidden and shown over and over makes no burst: the reads of a tab left open", async () => {
    await open();
    await flap(45); // 9 s
    expect(reads()).toBe(0);
    await flap(10); // the read that was due at 10 s, once
    expect(reads()).toBe(1);
    await flap(20); // 4 s with its answer held: never a second request
    expect(reads()).toBe(1);

    await answerWith(data("v2"));
    await flap(45);
    expect(reads()).toBe(1);
    await flap(10);
    expect(reads()).toBe(2);
  });

  it.each<[string, () => Response]>([
    ["the handler's fixed status", () => new Response(null, { status: 502 })],
    ["a refusal", () => new Response(null, { status: 403 })],
    ["an error status, whatever it carries", () => Response.json(board("v9"), { status: 500 })],
    ["JSON that is not a board", () => Response.json({ error: { code: "internal" } })],
    [
      "a board no card of which could be read",
      () => Response.json(answer([failed("support_open")])),
    ],
    ["a page that is neither the sign-in nor the busy page", () => pageAt("/admin/queue")],
  ])("a failed read (%s) keeps the last board, and the next read is 60 s later", async (_, bad) => {
    await open();
    await advance(EVERY);
    await answerWith(bad());
    expect(shown()).toBe("v1");
    await advance(SLOW - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
    expect(router.refresh).not.toHaveBeenCalled();

    // A read that succeeds brings the board and the 10 s back.
    await answerWith(data("v2"));
    expect(shown()).toBe("v2");
    await advance(EVERY);
    expect(reads()).toBe(3);
  });

  // #844, Vault N1: the busy page means the session's renewal did not answer in time. If the
  // API did take it, the old token is only good for its reuse grace (30 s): a new try a minute
  // later would end the session.
  it("after a read that ends at the busy page, asks once more at the usual pace, then waits the 60 s", async () => {
    await open();
    await advance(EVERY);
    await answerWith(pageAt(BUSY));
    // A read that failed: the last board stays, and the reader says so.
    expect(shown()).toBe("v1");
    expect(failing()).toBe(true);
    expect(router.refresh).not.toHaveBeenCalled();
    await advance(EVERY - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);

    // Busy again: no third quick try. It waits like any failure.
    await answerWith(pageAt(BUSY));
    expect(failing()).toBe(true);
    await advance(SLOW - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
    // And a third time in a row: still none.
    await answerWith(pageAt(BUSY));
    await advance(SLOW - 1);
    expect(reads()).toBe(3);
    await advance(1);
    expect(reads()).toBe(4);

    // A read that succeeds brings the board and the usual pace back, and the next busy page
    // has its one quick try again.
    await answerWith(data("v2"));
    expect(shown()).toBe("v2");
    expect(failing()).toBe(false);
    await advance(EVERY);
    expect(reads()).toBe(5);
    await answerWith(pageAt(BUSY));
    await advance(EVERY);
    expect(reads()).toBe(6);
  });

  it("a quick try that fails another way is a failure like any other: 60 s", async () => {
    await open();
    await advance(EVERY);
    await answerWith(pageAt(BUSY));
    await advance(EVERY);
    await answerWith(new Response(null, { status: 502 }));
    await advance(SLOW - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
    // And the busy page after it starts over: one quick try.
    await answerWith(pageAt(BUSY));
    await advance(EVERY);
    expect(reads()).toBe(4);
  });

  it("makes the quick try in a hidden tab too, then goes back to the hidden pace", async () => {
    await open();
    await visibility("hidden");
    await advance(SLOW);
    expect(reads()).toBe(1);
    await answerWith(pageAt(BUSY));
    await advance(EVERY - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);

    await answerWith(data("v2"));
    await advance(SLOW - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
  });

  it("still owes the quick try after a turn that asked nothing, the browser being offline", async () => {
    await open();
    await visibility("hidden");
    await advance(SLOW);
    await answerWith(pageAt(BUSY));
    // Offline when the quick try is due: that turn asks nothing.
    await advance(3000);
    await network(false);
    await advance(EVERY - 3000);
    expect(reads()).toBe(1);
    // Back online two seconds later, the tab still hidden: the try is made at once (the last
    // request is 10 s old or more), not a slow interval later.
    await advance(2000);
    await network(true);
    await advance(0);
    expect(reads()).toBe(2);
    // It was the one quick try: busy again, the reader waits the 60 s.
    await answerWith(pageAt(BUSY));
    await advance(SLOW - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
  });

  it("does not put the quick try off, or bring it forward, when the tab is hidden and shown", async () => {
    await open();
    await advance(EVERY);
    await answerWith(pageAt(BUSY));
    await flap(10); // 2 s
    await visibility("hidden");
    await advance(EVERY - 2000 - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("after a failed read, hidden and shown over and over still waits the 60 s", async () => {
    await open();
    await advance(EVERY);
    await answerWith(new Response(null, { status: 502 }));
    await flap(150); // 30 s
    await visibility("hidden");
    await advance(15_000);
    await visibility("visible");
    await advance(15_000 - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("a read with no answer at all keeps the last board, and backs off the same", async () => {
    await open();
    await advance(EVERY);
    await failWith(new TypeError("Failed to fetch"));
    expect(shown()).toBe("v1");
    await advance(SLOW - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("gives up a read that has no answer after 60 s, then reads again 60 s later", async () => {
    await open();
    await advance(EVERY);
    const signal = held[0]?.signal;
    await advance(SLOW - 1);
    expect(signal?.aborted).toBe(false);
    await advance(1);
    expect(signal?.aborted).toBe(true);
    expect(shown()).toBe("v1");

    await advance(SLOW - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("a slow interval set beyond what a timer holds: a read is not given up at once, and the next one waits (#844)", async () => {
    // 30 days, typed to mean "almost never": a timer asked for that many ms fires at once
    // (a browser's, and this test's), so the settings never hand the reader more than one holds.
    vi.stubEnv("HOME_REFRESH_SECONDS", "10");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "2592000");
    reading = { ...READING, everyMs: homeRefreshMs("ok"), slowMs: homeRefreshMs("failed") };
    await open();
    await advance(EVERY);
    expect(reads()).toBe(1);

    // The read is still waited for a second on, and an hour on: its deadline is the slow
    // interval, not now.
    await advance(1_000);
    expect(held[0]?.signal.aborted).toBe(false);
    await advance(3_600_000);
    expect(held[0]?.signal.aborted).toBe(false);
    expect(reads()).toBe(1);

    // It fails: the next read is a slow interval away, not at once and not within the day.
    await failWith(new TypeError("fetch failed"));
    await advance(86_400_000);
    expect(reads()).toBe(1);
    expect(shown()).toBe("v1");
  });

  it("with no board yet (the page's own read failed): reads 60 s later, and shows the board by itself", async () => {
    for (const none of [null, answer([failed("support_open")])]) {
      await open(none);
      expect(shown()).toBe("no board");
      await advance(SLOW - 1);
      expect(reads()).toBe(0);
      await advance(1);
      expect(reads()).toBe(1);

      await answerWith(data("v5"));
      expect(shown()).toBe("v5");
      await advance(EVERY);
      expect(reads()).toBe(2);

      await leave();
      fetchMock.mockClear();
      held = [];
      root = createRoot(host);
    }
  });

  it("the page read again: its board is taken at once, and the reader starts over from it", async () => {
    await open();
    await advance(EVERY - 1000);
    await open(board("v2", 9));
    expect(shown()).toBe("v2");
    // A whole interval from the page's read, not the second left of the old one.
    await advance(EVERY - 1);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);
  });

  it("the page read again after failed reads: its board shows, and the 10 s are back", async () => {
    await open(null);
    await advance(SLOW);
    await answerWith(new Response(null, { status: 502 }));
    expect(shown()).toBe("no board");

    await open(board("v2"));
    expect(shown()).toBe("v2");
    await advance(EVERY);
    expect(reads()).toBe(2);
  });

  it("the page read again while a request is in flight: that request is given up, one stays", async () => {
    await open();
    await advance(EVERY);
    const signal = held[0]?.signal;
    await open(board("v2", 10));
    expect(signal?.aborted).toBe(true);
    expect(shown()).toBe("v2");
    await advance(EVERY);
    expect(reads()).toBe(2);
    expect(held.filter((request) => !request.signal.aborted)).toHaveLength(1);
  });

  it("never goes back in time: an older board, from the page or from a read, is not taken", async () => {
    await open(board("v5", 30));
    await open(board("v4", 20));
    expect(shown()).toBe("v5");
    await advance(EVERY);
    await answerWith(Response.json(board("v3", 10)));
    expect(shown()).toBe("v5");
    // That read did not fail: the next one is 10 s later.
    await advance(EVERY);
    expect(reads()).toBe(2);
  });

  it("the page read again with no board: the last board stays, and the reader slows down", async () => {
    await open();
    await open(null);
    expect(shown()).toBe("v1");
    await advance(SLOW - 1);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);
  });

  it("brought back by the browser's Back as it first arrived: that old board is read again at once", async () => {
    const first = board("v1");
    const arrival = Date.now();
    await open(first);
    expect(arrived()).toBeNull(); // just read
    await advance(EVERY);
    await answerWith(data("v2"));
    await leave();
    await advance(5 * 60_000);

    // The same board the page brought five minutes ago, not the one the reader had last.
    root = createRoot(host);
    await open(first);
    expect(shown()).toBe("v1");
    expect(arrived()).toBe(String(arrival)); // and it says since when
    await advance(0);
    expect(reads()).toBe(2);
    await answerWith(Response.json(board("v3", 310)));
    expect(shown()).toBe("v3");
    expect(arrived()).toBeNull();
    await advance(EVERY - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
  });

  it("brought back while the API is down: the old board stays, and goes on saying since when", async () => {
    const first = board("v1");
    const arrival = Date.now();
    await open(first);
    await leave();
    await advance(5 * 60_000);
    root = createRoot(host);
    await open(first);
    await advance(0);
    await answerWith(new Response(null, { status: 502 }));
    expect(shown()).toBe("v1");
    expect(arrived()).toBe(String(arrival));

    // The page read again brings a board of its own: that one is just read.
    await open(board("v2", 400));
    expect(arrived()).toBeNull();
  });

  it("brought back within the 10 s of its arrival: the read comes when the 10 s are over", async () => {
    const first = board("v1");
    await open(first);
    await advance(3000);
    await leave();
    await advance(2000);
    root = createRoot(host);
    await open(first);
    await advance(4999);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);
  });

  it("a read sent to the sign-in page means the session is over: the page is read again, once", async () => {
    await open();
    await advance(EVERY);
    await answerWith(pageAt("/admin/login?next=%2Fadmin%2Fhome%2Fdata"));
    expect(router.refresh).toHaveBeenCalledTimes(1);
    expect(shown()).toBe("v1");
    // If the page stays (the sign-in was still good), the reader goes on, slowly.
    await advance(SLOW - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
    expect(router.refresh).toHaveBeenCalledTimes(1);
  });

  it("a read sent to the change of a temporary password: the page is read again, once (#857)", async () => {
    await open();
    await advance(EVERY);
    await answerWith(pageAt("/admin/change-password"));
    expect(router.refresh).toHaveBeenCalledTimes(1);
    expect(shown()).toBe("v1");
    await advance(SLOW);
    expect(reads()).toBe(2);
    expect(router.refresh).toHaveBeenCalledTimes(1);
  });

  it("stops when the page is left: the request in flight is given up, and nothing reads again", async () => {
    await open();
    await advance(EVERY);
    const signal = held[0]?.signal;
    expect(signal?.aborted).toBe(false);

    await leave();
    expect(signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    await visibility("hidden");
    await visibility("visible");
    await advance(10 * SLOW);
    expect(reads()).toBe(1);
    expect(router.refresh).not.toHaveBeenCalled();
  });

  it("left with a request in flight: an answer that lands late changes nothing, and reads no page", async () => {
    // A request that cannot be given up: its answer comes after the page is left.
    let late: (response: Response) => void = () => undefined;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (late = resolve)));
    await open();
    await advance(EVERY);
    await leave();
    await act(async () => {
      late(pageAt("/admin/login?next=%2Fadmin%2Fhome%2Fdata"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(router.refresh).not.toHaveBeenCalled();
    await advance(10 * SLOW);
    expect(reads()).toBe(1);
  });

  it("listens for the tab being hidden only while the page is open", async () => {
    const add = vi.spyOn(document, "addEventListener");
    const remove = vi.spyOn(document, "removeEventListener");
    await open();
    const listeners = add.mock.calls.filter(([type]) => type === "visibilitychange");
    expect(listeners).toHaveLength(1);
    await leave();
    expect(remove).toHaveBeenCalledWith("visibilitychange", listeners[0]?.[1]);
    add.mockRestore();
    remove.mockRestore();
  });

  it("listens for the browser going offline and coming back only while the page is open", async () => {
    const add = vi.spyOn(window, "addEventListener");
    const remove = vi.spyOn(window, "removeEventListener");
    await open();
    for (const type of ["online", "offline"]) {
      const listeners = add.mock.calls.filter(([added]) => added === type);
      expect(listeners, type).toHaveLength(1);
    }
    const added = add.mock.calls.filter(([type]) => type === "online" || type === "offline");
    await leave();
    for (const [type, listener] of added) expect(remove).toHaveBeenCalledWith(type, listener);
    add.mockRestore();
    remove.mockRestore();
    // Gone with the page: what the browser says later starts nothing.
    await network(false);
    await network(true);
    await advance(10 * SLOW);
    expect(reads()).toBe(0);
  });

  it("says its reads are failing from the first one that fails until one succeeds", async () => {
    await open();
    expect(failing()).toBe(false);
    await advance(EVERY);
    await answerWith(new Response(null, { status: 502 }));
    expect(failing()).toBe(true);
    expect(shown()).toBe("v1");
    await advance(SLOW);
    await failWith(new TypeError("Failed to fetch"));
    expect(failing()).toBe(true);
    await advance(SLOW);
    await answerWith(data("v2"));
    expect(failing()).toBe(false);
    expect(shown()).toBe("v2");
  });

  it("is failing while there is no board yet, and when the page read again brings none", async () => {
    await open(null);
    expect(failing()).toBe(true);
    await advance(SLOW);
    await answerWith(data("v1"));
    expect(failing()).toBe(false);

    // The page read again: with a board its read succeeded, with none it failed.
    await open(board("v2", 5));
    expect(failing()).toBe(false);
    await open(null);
    expect(failing()).toBe(true);
    expect(shown()).toBe("v2");
    await open(board("v3", 9));
    expect(failing()).toBe(false);
  });

  it("offline, nothing is asked: each turn is a read that failed, 60 s apart", async () => {
    await open();
    onLine.mockReturnValue(false);
    await advance(EVERY);
    expect(reads()).toBe(0);
    expect(failing()).toBe(true);
    expect(shown()).toBe("v1");
    await advance(10 * SLOW);
    expect(reads()).toBe(0);
    expect(vi.getTimerCount()).toBe(1); // the one poller, waiting for its next turn
  });

  it("says so at once when the browser goes offline, without waiting for a read to fail", async () => {
    await open();
    await advance(EVERY / 2);
    await network(false);
    expect(failing()).toBe(true);
    expect(reads()).toBe(0);
  });

  it("back online: reads at once when the last read is older than 10 s, then every 10 s", async () => {
    await open();
    await network(false);
    await advance(EVERY + 5_000);
    expect(reads()).toBe(0);
    await network(true);
    await advance(0);
    expect(reads()).toBe(1);
    expect(failing()).toBe(true); // until the read says otherwise
    await answerWith(data("v2"));
    expect(failing()).toBe(false);
    expect(shown()).toBe("v2");
    await advance(EVERY - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("back online within 10 s of the last read: waits until the 10 s are up", async () => {
    await open();
    await advance(EVERY);
    await answerWith(data("v2"));
    await advance(2_000);
    await network(false);
    await advance(2_000);
    await network(true);
    expect(reads()).toBe(1);
    await advance(EVERY - 4_000 - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("back online in a hidden tab: the slow cadence stays", async () => {
    await open();
    await visibility("hidden");
    await network(false);
    await advance(EVERY + 5_000);
    await network(true);
    await advance(0);
    expect(reads()).toBe(0); // 15 s after the last request: due in a tab that shows, not here
    await advance(SLOW - EVERY - 5_000 - 1);
    expect(reads()).toBe(0);
    await advance(1);
    expect(reads()).toBe(1);
  });

  it("an offline turn is not a read: back online after one, the next read comes at once", async () => {
    await open();
    await advance(EVERY);
    await answerWith(data("v2"));
    await network(false);
    await advance(SLOW + 2_000); // the turn 60 s on asked nothing
    expect(reads()).toBe(1);
    await network(true);
    await advance(0);
    expect(reads()).toBe(2); // the last request is 62 s old: not another 8 s of waiting
    await answerWith(data("v3"));
    expect(failing()).toBe(false);
    // And the interval is back: no second read on its heels.
    await advance(EVERY - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
  });

  it("back online while the API fails: a read sooner than the slow interval, never within 10 s of the last request", async () => {
    await open();
    await advance(EVERY);
    await answerWith(new Response(null, { status: 502 }));
    expect(failing()).toBe(true);
    await advance(4_000);
    await network(false);
    await network(true);
    await advance(0);
    expect(reads()).toBe(1);
    await advance(EVERY - 4_000 - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
    // It fails again, and nothing says the network changed: the slow interval, as before.
    await answerWith(new Response(null, { status: 502 }));
    await advance(SLOW - 1);
    expect(reads()).toBe(2);
    await advance(1);
    expect(reads()).toBe(3);
  });

  it("offline and online over and over makes no burst: one read, then one per 10 s at most", async () => {
    await open();
    await advance(EVERY);
    await answerWith(data("v2"));
    for (let turn = 0; turn < 20; turn += 1) {
      await network(false);
      await advance(100);
      await network(true);
      await advance(100);
    }
    expect(reads()).toBe(1); // 4 s after the last read: not due yet
    await advance(EVERY - 4_000);
    expect(reads()).toBe(2);
    for (let turn = 0; turn < 20; turn += 1) {
      await network(false);
      await network(true);
      await advance(0);
    }
    expect(reads()).toBe(2); // one in flight: never a second
    expect(held).toHaveLength(1);
  });

  it("back online, a read that fails again goes back to the slow cadence", async () => {
    await open();
    await network(false);
    await advance(EVERY + 5_000);
    await network(true);
    await advance(0);
    expect(reads()).toBe(1);
    await answerWith(new Response(null, { status: 502 }));
    await advance(SLOW - 1);
    expect(reads()).toBe(1);
    await advance(1);
    expect(reads()).toBe(2);
  });

  it("left while it waits for the next read: no timer is left behind", async () => {
    await open();
    await advance(EVERY / 2);
    await leave();
    expect(vi.getTimerCount()).toBe(0);
    await advance(10 * SLOW);
    expect(reads()).toBe(0);
  });
});
