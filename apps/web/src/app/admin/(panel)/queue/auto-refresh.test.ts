// @vitest-environment jsdom
import {
  act,
  createElement,
  Fragment,
  Suspense,
  use,
  useEffect,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/*
 * The router's refresh as the App Router does it: it sets the page to an answer that is not
 * there yet, and React shows the new page only once the answer arrives (the update suspends in
 * the transition the refresh runs in). Here the test holds each answer until it releases it.
 * As on the panel's pages, AutoRefresh is part of the page that comes back, and its interval
 * comes with the answer (longer when the page's own read failed).
 */
type Read = { text: string; everyMs: number };
type Answer = Promise<Read>;
const router = vi.hoisted(() => ({ refresh: vi.fn<() => void>() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

import { AutoRefresh } from "./auto-refresh";

const EVERY = 10_000;

/** An answer already there: React reads a settled thenable without suspending. */
function ready(value: Read): Answer {
  return Object.assign(Promise.resolve(value), { status: "fulfilled" as const, value });
}

const page: { setAnswer: Dispatch<SetStateAction<Answer>> } = { setAnswer: () => undefined };
let held: ((value: Read) => void)[] = [];
let applied: string[] = [];

function Board({ answer }: { answer: Answer }) {
  const { text, everyMs } = use(answer);
  useEffect(() => {
    applied.push(text);
  }, [text]);
  return createElement(
    Fragment,
    null,
    createElement(AutoRefresh, { everyMs }),
    createElement("p", null, text),
  );
}

function Page() {
  const [answer, set] = useState<Answer>(() => ready({ text: "read 0", everyMs: EVERY }));
  useEffect(() => {
    page.setAnswer = set;
  }, []);
  return createElement(Suspense, { fallback: "blank" }, createElement(Board, { answer }));
}

let root: Root;
let host: HTMLDivElement;
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const release = (text: string, everyMs = EVERY) =>
  act(async () => {
    held.shift()?.({ text, everyMs });
  });
const shown = () => host.textContent;
const visibility = (state: "visible" | "hidden") =>
  act(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: state });
    document.dispatchEvent(new Event("visibilitychange"));
  });

beforeEach(async () => {
  vi.useFakeTimers();
  held = [];
  applied = [];
  router.refresh.mockImplementation(() => {
    page.setAnswer(new Promise<Read>((resolve) => held.push(resolve)));
  });
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  host = document.createElement("div");
  root = createRoot(host);
  await act(async () => root.render(createElement(Page)));
});

afterEach(async () => {
  await act(async () => root.unmount());
  router.refresh.mockReset();
  vi.useRealTimers();
});

describe("AutoRefresh, the panel's polling (#835)", () => {
  it("refreshes once a whole interval has passed", async () => {
    await advance(EVERY - 1);
    expect(router.refresh).toHaveBeenCalledTimes(0);
    await advance(1);
    expect(router.refresh).toHaveBeenCalledTimes(1);
  });

  it("holds one refresh in flight while its answer is late: no second one, the old page stays", async () => {
    await advance(EVERY);
    await advance(3 * EVERY + 4_000);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    expect(shown()).toBe("read 0");

    await release("read 1");
    expect(shown()).toBe("read 1");
    // The late answer is put on the page once.
    expect(applied).toEqual(["read 0", "read 1"]);

    // The next refresh comes an interval after that answer, not on the old grid.
    await advance(EVERY - 1);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(router.refresh).toHaveBeenCalledTimes(2);
    await release("read 2");
    expect(applied).toEqual(["read 0", "read 1", "read 2"]);
  });

  it("waits the longer interval the page asks for after a failed read, then the usual one", async () => {
    await advance(EVERY);
    // The page comes back with its error state, which asks for a read every minute.
    await release("error state", 60_000);
    await advance(59_999);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(router.refresh).toHaveBeenCalledTimes(2);

    // That read worked: every ten seconds again, after it.
    await release("read 2");
    await advance(EVERY - 1);
    expect(router.refresh).toHaveBeenCalledTimes(2);
    await advance(1);
    expect(router.refresh).toHaveBeenCalledTimes(3);
  });

  it("keeps one refresh in flight while the tab flaps between hidden and shown", async () => {
    await advance(EVERY);
    for (let flap = 0; flap < 10; flap++) {
      await visibility("hidden");
      await advance(900);
      await visibility("visible");
      await advance(1_100);
    }
    expect(router.refresh).toHaveBeenCalledTimes(1);

    await release("read 1");
    await visibility("hidden");
    await advance(5 * EVERY);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    await visibility("visible");
    await advance(0);
    expect(router.refresh).toHaveBeenCalledTimes(2);
  });

  it("unmounted while an answer is held: no refresh after, and the late answer changes nothing", async () => {
    await advance(EVERY);
    const late = held.shift();
    await act(async () => root.unmount());
    await act(async () => late?.({ text: "read 1", everyMs: EVERY }));
    await advance(10 * EVERY);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
    // A fresh root for afterEach to unmount.
    root = createRoot(document.createElement("div"));
  });
});
