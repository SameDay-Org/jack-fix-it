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
 */
type Answer = Promise<string>;
const router = vi.hoisted(() => ({ refresh: vi.fn<() => void>() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

import { AutoRefresh } from "./auto-refresh";

const EVERY = 10_000;

/** An answer already there: React reads a settled thenable without suspending. */
function ready(value: string): Answer {
  return Object.assign(Promise.resolve(value), { status: "fulfilled" as const, value });
}

const page: { setAnswer: Dispatch<SetStateAction<Answer>> } = { setAnswer: () => undefined };
let held: ((value: string) => void)[] = [];
let applied: string[] = [];

function Shown({ answer }: { answer: Answer }) {
  const value = use(answer);
  useEffect(() => {
    applied.push(value);
  }, [value]);
  return createElement("p", null, value);
}

function Page({ everyMs }: { everyMs: number }) {
  const [answer, set] = useState<Answer>(() => ready("read 0"));
  useEffect(() => {
    page.setAnswer = set;
  }, []);
  return createElement(
    Fragment,
    null,
    createElement(AutoRefresh, { everyMs }),
    createElement(Suspense, { fallback: "blank" }, createElement(Shown, { answer })),
  );
}

let root: Root;
let host: HTMLDivElement;
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const release = (value: string) =>
  act(async () => {
    held.shift()?.(value);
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
    page.setAnswer(new Promise<string>((resolve) => held.push(resolve)));
  });
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  host = document.createElement("div");
  root = createRoot(host);
  await act(async () => root.render(createElement(Page, { everyMs: EVERY })));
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

  it("waits the longer interval after a failed read, and keeps its one refresh", async () => {
    await advance(EVERY);
    await release("error state");
    // The page that read badly asks for a read every minute.
    await act(async () => root.render(createElement(Page, { everyMs: 60_000 })));
    await advance(59_999);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(router.refresh).toHaveBeenCalledTimes(2);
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
    await act(async () => late?.("read 1"));
    await advance(10 * EVERY);
    expect(router.refresh).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
    // A fresh root for afterEach to unmount.
    root = createRoot(document.createElement("div"));
  });
});
