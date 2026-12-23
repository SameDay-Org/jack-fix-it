// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { Announce } from "./announce";
import { ANNOUNCE_MS } from "./live";

let root: Root;
let host: HTMLDivElement;

const say = (text: string | undefined) =>
  act(async () => root.render(createElement(Announce, { text })));
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const region = () => host.querySelector('[role="status"]');

beforeEach(() => {
  vi.useFakeTimers();
  host = document.createElement("div");
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.useRealTimers();
});

describe("what waits, said to a screen reader (#778)", () => {
  it("is one polite region for a screen reader only, in the page from the start and empty", async () => {
    await say("7 things need you.");
    expect(host.querySelectorAll('[role="status"]')).toHaveLength(1);
    expect(region()?.className).toBe("sr-only");
    // What the page says as it opens is not news.
    expect(region()?.textContent).toBe("");
    await advance(ANNOUNCE_MS * 3);
    expect(region()?.textContent).toBe("");
  });

  it("says the sentence when it changes", async () => {
    await say("7 things need you.");
    await say("8 things need you.");
    await advance(0);
    expect(region()?.textContent).toBe("8 things need you.");
  });

  it("says at most one sentence per 10 s: of changes that come closer, the last one, when the time is up", async () => {
    await say("7 things need you.");
    await say("8 things need you.");
    await advance(0);
    await advance(3_000);
    await say("9 things need you.");
    await advance(2_000);
    await say("10 things need you.");
    await advance(ANNOUNCE_MS - 5_000 - 1);
    expect(region()?.textContent).toBe("8 things need you.");
    await advance(1);
    expect(region()?.textContent).toBe("10 things need you.");
    // The next one waits its own 10 s from then.
    await say("11 things need you.");
    await advance(ANNOUNCE_MS - 1);
    expect(region()?.textContent).toBe("10 things need you.");
    await advance(1);
    expect(region()?.textContent).toBe("11 things need you.");
  });

  it("says a change at once when the last sentence is older than 10 s", async () => {
    await say("7 things need you.");
    await say("8 things need you.");
    await advance(ANNOUNCE_MS);
    await say("9 things need you.");
    await advance(0);
    expect(region()?.textContent).toBe("9 things need you.");
  });

  it("does not say a sentence that changed back before its turn", async () => {
    await say("7 things need you.");
    await say("8 things need you.");
    await advance(0);
    await say("9 things need you.");
    await advance(1_000);
    await say("8 things need you.");
    await advance(ANNOUNCE_MS * 2);
    expect(region()?.textContent).toBe("8 things need you.");
    expect(vi.getTimerCount()).toBe(0);
  });

  it("says nothing more once the board has no sentence, and leaves no timer when it goes", async () => {
    await say("7 things need you.");
    await say(undefined);
    await advance(0);
    expect(region()?.textContent).toBe("");
    await say("8 things need you.");
    await act(async () => root.render(null));
    expect(vi.getTimerCount()).toBe(0);
  });
});
