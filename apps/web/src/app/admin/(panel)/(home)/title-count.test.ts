// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BLINK_MS, TitleCount } from "./title-count";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const PLAIN = "John Got It Operations";
const fetchMock = vi.fn<typeof fetch>();
let root: Root;

const draw = (count: number | null, version: string | null = "v1") =>
  act(async () => root.render(createElement(TitleCount, { title: PLAIN, count, version })));
const visibility = (state: "visible" | "hidden") =>
  act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: state });
    document.dispatchEvent(new Event("visibilitychange"));
  });
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const reduceMotion = (reduce: boolean) =>
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduce && query.includes("reduce") }));

beforeEach(async () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", fetchMock);
  reduceMotion(false);
  document.title = PLAIN;
  await visibility("visible");
  root = createRoot(document.createElement("div"));
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  vi.useRealTimers();
});

describe("what waits, in the tab's title (#778 AC4)", () => {
  it("goes before the page's title; the title is plain when nothing waits or the board cannot say", async () => {
    await draw(7);
    expect(document.title).toBe(`(7) ${PLAIN}`);
    await draw(0, "v2");
    expect(document.title).toBe(PLAIN);
    await draw(3, "v3");
    expect(document.title).toBe(`(3) ${PLAIN}`);
    await draw(null, null);
    expect(document.title).toBe(PLAIN);
  });

  it("puts the count back when the page's title is written again, as each read of the page does", async () => {
    await draw(7);
    await act(async () => {
      document.title = PLAIN;
    });
    expect(document.title).toBe(`(7) ${PLAIN}`);

    // Not during a blink: for that second the plain title is what the tab says.
    await visibility("hidden");
    await draw(8, "v2");
    await act(async () => {
      document.querySelector("title")?.replaceChildren(PLAIN);
    });
    expect(document.title).toBe(PLAIN);
    await advance(BLINK_MS);
    expect(document.title).toBe(`(8) ${PLAIN}`);
  });

  it("starts no read: the board's own read is its only source (Vault N4)", async () => {
    await draw(7);
    await visibility("hidden");
    await draw(8, "v2");
    await advance(10 * BLINK_MS);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("blinks once when another version arrives in a hidden tab", async () => {
    await draw(7);
    await visibility("hidden");

    await draw(8, "v2");
    expect(document.title).toBe(PLAIN);
    await advance(BLINK_MS - 1);
    expect(document.title).toBe(PLAIN);
    await advance(1);
    expect(document.title).toBe(`(8) ${PLAIN}`);

    // Once: the same board read again changes nothing.
    await draw(8, "v2");
    await advance(10 * BLINK_MS);
    expect(document.title).toBe(`(8) ${PLAIN}`);
  });

  it("does not blink for the first board, in a visible tab, or when nothing waits any more", async () => {
    await visibility("hidden");
    await draw(7);
    expect(document.title).toBe(`(7) ${PLAIN}`);

    await visibility("visible");
    await draw(8, "v2");
    expect(document.title).toBe(`(8) ${PLAIN}`);

    await visibility("hidden");
    await draw(0, "v3");
    await advance(10 * BLINK_MS);
    expect(document.title).toBe(PLAIN);
  });

  it("does not take a read that failed for news: the same board back does not blink", async () => {
    await draw(7);
    await visibility("hidden");
    await draw(null, null);
    expect(document.title).toBe(PLAIN);
    await draw(7);
    expect(document.title).toBe(`(7) ${PLAIN}`);
  });

  it("ends the blink at once when the tab is shown", async () => {
    await draw(7);
    await visibility("hidden");
    await draw(8, "v2");
    await visibility("visible");
    expect(document.title).toBe(`(8) ${PLAIN}`);
  });

  it("does not blink under Reduce Motion: the count just changes", async () => {
    reduceMotion(true);
    await draw(7);
    await visibility("hidden");
    await draw(8, "v2");
    expect(document.title).toBe(`(8) ${PLAIN}`);
  });

  it("puts the plain title back when the board leaves", async () => {
    await draw(7);
    await act(async () => root.render(null));
    expect(document.title).toBe(PLAIN);
  });

  it("leaves another page's title alone, on the way in and on the way out", async () => {
    document.title = "Queue";
    await draw(7);
    expect(document.title).toBe("Queue");

    document.title = PLAIN;
    await draw(8, "v2");
    expect(document.title).toBe(`(8) ${PLAIN}`);
    document.title = "Queue";
    await act(async () => root.render(null));
    expect(document.title).toBe("Queue");
  });

  it("makes no title for a page that has none yet", async () => {
    document.querySelector("title")?.remove();
    await draw(7);
    expect(document.querySelector("title")).toBeNull();
  });
});
