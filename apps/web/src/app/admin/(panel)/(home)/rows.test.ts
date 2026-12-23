// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ROW_LEAVE_MS, ROW_NEW_MS } from "./live";
import { CardRows } from "./rows";

let root: Root;
let host: HTMLDivElement;
let reduce = false;

/** The card's rows, each a list item that says its name (and, if given, something after it). */
const draw = (ids: string[], after = "") =>
  act(async () =>
    root.render(
      createElement(CardRows, {
        rows: ids.map((id) => ({ id, node: createElement("li", null, `${id}${after}`) })),
      }),
    ),
  );
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const items = () => [...host.querySelectorAll("li")];
const names = () => items().map((row) => row.textContent);
const marked = (mark: string) =>
  items()
    .filter((row) => row.hasAttribute(mark))
    .map((row) => row.textContent);

beforeEach(() => {
  vi.useFakeTimers();
  reduce = false;
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduce && query.includes("reduce") }));
  host = document.createElement("div");
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("a card's rows on the open board (#778 AC3)", () => {
  it("draws the rows the card came with as they are: none of them is new", async () => {
    await draw(["a", "b"]);
    expect(names()).toEqual(["a", "b"]);
    expect(marked("data-new")).toEqual([]);
    expect(marked("data-leaving")).toEqual([]);
    expect(host.querySelector("ul")?.className).toContain("border-t border-panel-line");
  });

  it("marks a row that arrives, for the kit's new-row run, and only for as long as the run", async () => {
    await draw(["a", "b"]);
    await draw(["c", "a", "b"]);
    expect(names()).toEqual(["c", "a", "b"]);
    expect(marked("data-new")).toEqual(["c"]);
    // The run opens the row from nothing to its own height, which the browser measured.
    expect(items()[0]?.style.getPropertyValue("--panel-row-height")).toBe("0px");
    expect(host.querySelector("ul")?.className).toContain("*:data-new:animate-panel-row-open");

    await advance(ROW_NEW_MS - 1);
    expect(marked("data-new")).toEqual(["c"]);
    await advance(1);
    expect(marked("data-new")).toEqual([]);
    expect(items()[0]?.style.getPropertyValue("--panel-row-height")).toBe("");
  });

  it("measures a row once, before its run starts: one that leaves while it opens closes from its whole height", async () => {
    // jsdom lays nothing out: the row is told 53 px high, then 20 px, as far as its opening got.
    const height = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(53);
    try {
      await draw(["a", "b"]);
      await draw(["c", "a", "b"]);
      expect(items()[0]?.style.getPropertyValue("--panel-row-height")).toBe("53px");

      // The card is drawn again inside the run, and the row is gone from it.
      height.mockReturnValue(20);
      await draw(["a", "b"]);
      expect(marked("data-leaving")).toEqual(["c"]);
      expect(items()[0]?.style.getPropertyValue("--panel-row-height")).toBe("53px");
    } finally {
      height.mockRestore();
    }
  });

  it("draws nothing for an empty card, and the first row that comes arrives like any other", async () => {
    await draw([]);
    expect(host.innerHTML).toBe("");
    await draw(["a"]);
    expect(names()).toEqual(["a"]);
    expect(marked("data-new")).toEqual(["a"]);
  });

  it("closes a row that left where it was, out of reach, then takes it away", async () => {
    await draw(["a", "b", "c"], " (5 min)");
    await draw(["a", "c"], " (6 min)");
    // Still in its place, as it last was, while it closes; the others are as the card has them.
    expect(names()).toEqual(["a (6 min)", "b (5 min)", "c (6 min)"]);
    expect(marked("data-leaving")).toEqual(["b (5 min)"]);
    expect(marked("inert")).toEqual(["b (5 min)"]);
    expect(marked("data-new")).toEqual([]);
    expect(host.querySelector("ul")?.className).toContain("*:data-leaving:animate-panel-row-close");

    await advance(ROW_LEAVE_MS - 1);
    expect(names()).toHaveLength(3);
    await advance(1);
    expect(names()).toEqual(["a (6 min)", "c (6 min)"]);
    expect(marked("inert")).toEqual([]);
  });

  it("draws a row that leaves as the card last drew it, not as it was when the rows last changed", async () => {
    await draw(["a", "b", "c"], " (5 min)");
    await draw(["a", "b", "c"], " (6 min)"); // the same rows, 1 min on
    await draw(["a", "c"], " (7 min)");
    expect(names()).toEqual(["a (7 min)", "b (6 min)", "c (7 min)"]);
    // Drawn again while it closes (the board's ages tick): it stays as it left.
    await draw(["a", "c"], " (8 min)");
    expect(names()).toEqual(["a (8 min)", "b (6 min)", "c (8 min)"]);
    await advance(ROW_LEAVE_MS);
    expect(names()).toEqual(["a (8 min)", "c (8 min)"]);

    // It comes back, changes, and leaves again: the row that closes is the later one.
    await draw(["a", "b", "c"], " (9 min)");
    await advance(ROW_NEW_MS);
    await draw(["a", "c"], " (10 min)");
    expect(names()).toEqual(["a (10 min)", "b (9 min)", "c (10 min)"]);
  });

  it("takes a second change while a row closes: both close, each for its whole run at most", async () => {
    await draw(["a", "b", "c"]);
    await draw(["a", "c"]);
    await advance(ROW_LEAVE_MS - 60);
    await draw(["a"]);
    expect(names()).toEqual(["a", "b", "c"]);
    expect(marked("data-leaving")).toEqual(["b", "c"]);
    expect(marked("inert")).toEqual(["b", "c"]);
    // The wait starts over with the second row: neither is taken away before its run ends.
    await advance(ROW_LEAVE_MS - 1);
    expect(names()).toEqual(["a", "b", "c"]);
    await advance(1);
    expect(names()).toEqual(["a"]);
    expect(marked("data-leaving")).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("closes the last row of a card, then draws nothing", async () => {
    await draw(["a"]);
    await draw([]);
    expect(marked("data-leaving")).toEqual(["a"]);
    await advance(ROW_LEAVE_MS);
    expect(host.innerHTML).toBe("");
  });

  it("lets a row that comes back while it closes simply stay: not leaving, not new", async () => {
    await draw(["a", "b"]);
    await draw(["a"]);
    expect(marked("data-leaving")).toEqual(["b"]);
    await draw(["a", "b"]);
    expect(names()).toEqual(["a", "b"]);
    expect(marked("data-leaving")).toEqual([]);
    expect(marked("inert")).toEqual([]);
    expect(marked("data-new")).toEqual([]);
    await advance(ROW_LEAVE_MS + ROW_NEW_MS);
    expect(names()).toEqual(["a", "b"]);
  });

  it("handles one row arriving as another leaves: the one closes, then the other's mark ends", async () => {
    await draw(["a", "b"]);
    await draw(["c", "b"]);
    expect(names()).toEqual(["a", "c", "b"]);
    expect(marked("data-leaving")).toEqual(["a"]);
    expect(marked("data-new")).toEqual(["c"]);
    await advance(ROW_LEAVE_MS);
    expect(names()).toEqual(["c", "b"]);
    expect(marked("data-new")).toEqual(["c"]);
    await advance(ROW_NEW_MS);
    expect(marked("data-new")).toEqual([]);
  });

  it("under Reduce Motion the rows are what the card holds, at once: no mark, no row kept", async () => {
    reduce = true;
    await draw(["a", "b"]);
    await draw(["c", "a"]);
    expect(names()).toEqual(["c", "a"]);
    expect(marked("data-new")).toEqual([]);
    expect(marked("data-leaving")).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("leaves no timer behind when its card goes", async () => {
    await draw(["a", "b"]);
    await draw(["b", "c"]);
    await act(async () => root.render(null));
    expect(vi.getTimerCount()).toBe(0);
  });
});
