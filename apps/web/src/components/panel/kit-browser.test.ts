// @vitest-environment jsdom
import { act, createElement, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { element } from "@/lib/test-helpers";

import { Count, COUNT_MS } from "./count";
import { LiveRows, markNewRows } from "./live-rows";
import { Toaster } from "./toast";
import { dismissToast, toast, toastsNow, TOAST_SUCCESS_MS } from "./toast-store";
import { WorkBar } from "./work-bar";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let container: HTMLDivElement;

async function render(element: ReactElement): Promise<void> {
  await act(async () => root.render(element));
}

/** Whether the reader asked for reduced motion, as the browser would answer. */
function reduceMotion(reduce: boolean): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: reduce && query.includes("prefers-reduced-motion"),
  }));
}

beforeEach(() => {
  vi.useFakeTimers();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  for (const item of toastsNow()) dismissToast(item.id);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("Toaster", () => {
  const regions = () => ({
    alert: container.querySelector('[role="alert"]'),
    status: container.querySelector('[role="status"]'),
  });

  it("has both live regions on the page before any message, so each one is announced", async () => {
    await render(createElement(Toaster, { dismissLabel: "Dismiss" }));
    const { alert, status } = regions();
    expect(alert?.childElementCount).toBe(0);
    expect(status?.childElementCount).toBe(0);
  });

  it("announces a success politely and an error at once", async () => {
    await render(createElement(Toaster, { dismissLabel: "Dismiss" }));
    await act(async () => {
      toast("success", "Status saved.");
      toast("error", "The status did not change.");
    });
    const { alert, status } = regions();
    expect(status?.textContent).toBe("Status saved.");
    expect(alert?.textContent).toBe("The status did not change.");
    expect(status?.querySelector("[data-tone]")?.getAttribute("data-tone")).toBe("success");
    // The icon tells the two apart, not only the color; it is not read out.
    expect(alert?.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
  });

  it("lets a success leave by itself and keeps an error until it is dismissed", async () => {
    await render(createElement(Toaster, { dismissLabel: "Dismiss" }));
    await act(async () => {
      toast("success", "Status saved.");
      toast("error", "The status did not change.");
    });
    await act(async () => vi.advanceTimersByTime(TOAST_SUCCESS_MS - 1));
    expect(regions().status?.childElementCount).toBe(1);
    await act(async () => vi.advanceTimersByTime(1));
    expect(regions().status?.childElementCount).toBe(0);
    await act(async () => vi.advanceTimersByTime(60 * 60 * 1000));
    expect(regions().alert?.childElementCount).toBe(1);

    const dismiss = regions().alert?.querySelector<HTMLButtonElement>("button");
    expect(dismiss?.getAttribute("aria-label")).toBe("Dismiss");
    await act(async () => dismiss?.click());
    expect(regions().alert?.childElementCount).toBe(0);
  });
});

describe("Count", () => {
  /** Frames the test runs by hand, with the clock they see. */
  let frames: ((now: number) => void)[];
  let clock: number;

  beforeEach(() => {
    frames = [];
    clock = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => clock);
    vi.stubGlobal("requestAnimationFrame", (run: (now: number) => void) => frames.push(run));
    vi.stubGlobal("cancelAnimationFrame", () => {});
  });

  const text = () => container.textContent;
  function frame(ms: number): void {
    clock += ms;
    frames.shift()?.(clock);
  }

  it("renders the count at once, in the reader's digits, and does not run on the way in", async () => {
    reduceMotion(false);
    await render(createElement(Count, { value: 1234, locale: "en" }));
    expect(text()).toBe("1,234");
    expect(container.querySelector("span")?.className).toContain("tabular-nums");
    expect(frames).toHaveLength(0);
  });

  it("runs from the old value to the new one, and ends exactly on it", async () => {
    reduceMotion(false);
    await render(createElement(Count, { value: 2, locale: "en" }));
    await render(createElement(Count, { value: 12, locale: "en" }));
    expect(text()).toBe("2"); // the first paint after the change still shows the old value
    frame(COUNT_MS / 2);
    expect(Number(text())).toBeGreaterThan(2);
    expect(Number(text())).toBeLessThan(12);
    frame(COUNT_MS / 2);
    expect(text()).toBe("12");
    expect(frames).toHaveLength(0);
  });

  it("just changes under Reduce Motion: no frame is asked for", async () => {
    reduceMotion(true);
    await render(createElement(Count, { value: 2, locale: "en" }));
    await render(createElement(Count, { value: 12, locale: "en" }));
    expect(text()).toBe("12");
    expect(frames).toHaveLength(0);
  });

  // The steps between 4.6 and 4.2 are not figures anyone should read, and a run that rounded
  // would end on "4" with React none the wiser.
  it.each([
    [4.6, 4.2, "4.2"],
    [4, 4.5, "4.5"],
    [4.5, 5, "5"],
  ])("changes at once when a value is not whole (%d to %d)", async (from, to, shown) => {
    reduceMotion(false);
    await render(createElement(Count, { value: from, locale: "en" }));
    await render(createElement(Count, { value: to, locale: "en" }));
    expect(text()).toBe(shown);
    expect(frames).toHaveLength(0);
  });

  it("shows the new value when it changes again in the middle of a run", async () => {
    reduceMotion(false);
    await render(createElement(Count, { value: 2, locale: "en" }));
    await render(createElement(Count, { value: 12, locale: "en" }));
    frame(COUNT_MS / 2);
    await render(createElement(Count, { value: 4.5, locale: "en" }));
    expect(text()).toBe("4.5");
  });
});

describe("LiveRows", () => {
  const row = (name: string): HTMLLIElement =>
    Object.assign(document.createElement("li"), { textContent: name });
  const record = (added: Node[], removed: Node[] = []): MutationRecord =>
    ({ addedNodes: added, removedNodes: removed }) as unknown as MutationRecord;

  it("marks a row that a refresh brought, under the same address", () => {
    const arrived = row("JF-000125");
    markNewRows([record([arrived])], { href: "/admin/queue" }, "/admin/queue");
    expect(arrived.dataset.new).toBe("");
  });

  // React moves a row by taking it out and putting it back, which would start the run again.
  it("takes the mark off when the row's own run ends, so a row that moves later does not fade in twice", () => {
    const arrived = row("JF-000125");
    const badge = arrived.appendChild(document.createElement("span"));
    markNewRows([record([arrived])], { href: "/admin/queue" }, "/admin/queue");

    // The end of a run of something inside the row is not the row's.
    badge.dispatchEvent(new Event("animationend", { bubbles: true }));
    expect(arrived.dataset.new).toBe("");

    arrived.dispatchEvent(new Event("animationend", { bubbles: true }));
    expect(arrived.hasAttribute("data-new")).toBe(false);
  });

  it("marks nothing when the address changed: another tab, filter or page is not news", () => {
    const seen = { href: "/admin/queue" };
    const first = row("JF-000125");
    markNewRows([record([first])], seen, "/admin/queue?tab=urgent");
    expect(first.dataset.new).toBeUndefined();
    // From then on that address is the one being watched.
    const later = row("JF-000126");
    markNewRows([record([later])], seen, "/admin/queue?tab=urgent");
    expect(later.dataset.new).toBe("");
  });

  it("does not mark a row that only moved", () => {
    const moved = row("JF-000120");
    markNewRows([record([], [moved]), record([moved])], { href: "/q" }, "/q");
    expect(moved.dataset.new).toBeUndefined();
  });

  it("watches its own list, and animates only the rows it marked", async () => {
    vi.useRealTimers();
    await render(
      element(LiveRows, { className: "flex" }, createElement("li", { key: "a" }, "JF-000124")),
    );
    const list = container.querySelector("ul");
    expect(list?.className).toContain("*:data-new:animate-panel-row");
    expect(list?.className).toContain("flex");
    const arrived = row("JF-000125");
    list?.prepend(arrived);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(arrived.dataset.new).toBe("");
    expect(list?.lastElementChild?.hasAttribute("data-new")).toBe(false);
  });

  it("can be a table body", async () => {
    await render(
      createElement("table", null, element(LiveRows, { as: "tbody" }, createElement("tr"))),
    );
    expect(container.querySelector("tbody > tr")).not.toBeNull();
  });
});

describe("WorkBar", () => {
  /** The elements being watched for their size, as the browser's `ResizeObserver` holds them. */
  const watched: { target: Element; report: () => void }[] = [];

  beforeEach(() => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(private readonly callback: ResizeObserverCallback) {}
        observe(target: Element): void {
          watched.push({ target, report: () => this.callback([], this as never) });
        }
        disconnect(): void {
          watched.splice(0, watched.length);
        }
      },
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    watched.splice(0, watched.length);
  });

  async function draw(height: number, top = 56): Promise<void> {
    const bar = container.querySelector<HTMLElement>('[data-part="bar"]');
    if (!bar) throw new Error("no bar");
    bar.getBoundingClientRect = () => ({ height, top }) as DOMRect;
    await act(async () => {
      for (const { target, report } of watched) if (target === bar) report();
    });
  }

  it("is the list's sticky bar, and says its height to the block it heads as it changes", async () => {
    await render(element(WorkBar, {}, createElement("nav", null, "tabs")));
    const bar = container.querySelector<HTMLElement>('[data-part="bar"]');
    // Under the top bar, whose 56 px do not grow on a wide screen (theme/panel.css), and over
    // the page's whole width, margins included, at every width.
    expect(bar?.className.split(" ")).toEqual(
      expect.arrayContaining([
        "sticky",
        "top-[3.5rem]",
        "md:-mx-8",
        "min-[90rem]:-mx-12",
        "min-[90rem]:px-12",
        "min-[120rem]:-mx-16",
        "min-[120rem]:px-16",
      ]),
    );
    expect(watched.map(({ target }) => target)).toEqual([bar]);

    await draw(64);
    expect(container.style.getPropertyValue("--work-bar")).toBe("64px");
    // Long tabs wrap to a second line: the rows' scroll margin follows.
    await draw(111.2);
    expect(container.style.getPropertyValue("--work-bar")).toBe("112px");

    await act(async () => root.unmount());
    expect(container.style.getPropertyValue("--work-bar")).toBe("");
    expect(watched).toEqual([]);
    root = createRoot(container);
  });

  it("scrolls away with the page when it would take over 40% of the screen, covering nothing", async () => {
    vi.stubGlobal("innerHeight", 390);
    await render(element(WorkBar, {}, createElement("nav", null, "tabs")));
    const bar = container.querySelector<HTMLElement>('[data-part="bar"]');
    if (!bar) throw new Error("no bar");
    const scrolled = vi.fn();
    bar.scrollIntoView = scrolled;

    await draw(112);
    expect(bar.dataset.sticks).toBe("true");
    expect(container.style.getPropertyValue("--work-bar")).toBe("112px");
    // Taller than 156 px on a 390 px screen, its place above the screen: it goes, and comes back
    // into view under the top bar; the rows keep no room for it.
    await draw(200, -600);
    expect(bar.dataset.sticks).toBe("false");
    expect(container.style.getPropertyValue("--work-bar")).toBe("0px");
    expect(scrolled).toHaveBeenCalledExactlyOnceWith({ block: "start" });
    expect(bar.className.split(" ")).toContain("data-[sticks=false]:static");

    // A taller screen (the phone turned upright, the zoom undone): it stays put again.
    vi.stubGlobal("innerHeight", 844);
    await act(async () => window.dispatchEvent(new Event("resize")));
    expect(bar.dataset.sticks).toBe("true");
    expect(container.style.getPropertyValue("--work-bar")).toBe("200px");
  });

  it("is not moved when it stops staying put where the page already shows it", async () => {
    vi.stubGlobal("innerHeight", 390);
    await render(element(WorkBar, {}, createElement("nav", null, "tabs")));
    const bar = container.querySelector<HTMLElement>('[data-part="bar"]');
    if (!bar) throw new Error("no bar");
    const scrolled = vi.fn();
    bar.scrollIntoView = scrolled;

    // Opened at the top of the page: it is where it was, in view.
    await draw(200, 120);
    expect(bar.dataset.sticks).toBe("false");
    expect(scrolled).not.toHaveBeenCalled();
  });
});
