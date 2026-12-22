// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { element } from "@/lib/test-helpers";

import { FilterBar } from "./filter-bar";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let container: HTMLDivElement;

/** The bars being watched for their size, as the browser's `ResizeObserver` would hold them. */
const watched: { target: Element; report: () => void }[] = [];

beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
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

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
  watched.splice(0, watched.length);
});

const theBar = (): HTMLElement => {
  const bar = container.querySelector<HTMLElement>('[data-part="bar"]');
  if (!bar) throw new Error("no bar");
  return bar;
};

/** Draws the bar `height` px tall (its top at `top`), as layout would, and lets its observer see it. */
async function drawBar(height: number, top = 56): Promise<void> {
  const bar = theBar();
  bar.getBoundingClientRect = () => ({ height, top }) as DOMRect;
  await act(async () => {
    for (const { target, report } of watched) if (target === bar) report();
  });
}

async function render(applied: string | null = null): Promise<void> {
  const form = createElement(
    "form",
    { method: "get", action: "/admin/queue" },
    createElement("input", { name: "zip", defaultValue: "" }),
  );
  await act(async () => root.render(element(FilterBar, { toggle: "Filters", applied }, form)));
}

const toggle = (): HTMLButtonElement => {
  const button = container.querySelector<HTMLButtonElement>("button[aria-expanded]");
  if (!button) throw new Error("no toggle");
  return button;
};
const fields = (): HTMLElement => {
  const region = document.getElementById(toggle().getAttribute("aria-controls") ?? "");
  if (!region) throw new Error("the toggle controls nothing");
  return region;
};

describe("the queue's filter bar", () => {
  it("starts closed on a phone, with the fields out of sight under 1024 px only", async () => {
    await render();

    expect(toggle().getAttribute("aria-expanded")).toBe("false");
    expect(toggle().textContent).toBe("Filters");
    expect(toggle().type).toBe("button");
    expect(fields().className).toBe("max-lg:hidden");
    expect(fields().querySelector("form")).not.toBeNull();
    // The button itself is for a phone; from 1024 px the fields are simply there.
    expect(toggle().parentElement?.className.split(" ")).toContain("lg:hidden");
  });

  it("opens and closes on its button, and says so to a screen reader", async () => {
    await render();

    await act(async () => toggle().click());
    expect(toggle().getAttribute("aria-expanded")).toBe("true");
    expect(fields().className).not.toContain("max-lg:hidden");

    await act(async () => toggle().click());
    expect(toggle().getAttribute("aria-expanded")).toBe("false");
    expect(fields().className).toBe("max-lg:hidden");
  });

  it("keeps what was typed while it is closed: the form is hidden, never taken away", async () => {
    await render();
    const input = (): HTMLInputElement | null => container.querySelector('input[name="zip"]');
    const typed = input();
    if (!typed) throw new Error("no field");
    typed.value = "33301";

    await act(async () => toggle().click());
    await act(async () => toggle().click());

    expect(input()).toBe(typed);
    expect(input()?.value).toBe("33301");
  });

  it("is reached and worked from the keyboard: a real button, in the page's order", async () => {
    await render();

    toggle().focus();
    expect(document.activeElement).toBe(toggle());
    expect(toggle().tabIndex).toBe(0);
    expect(toggle().disabled).toBe(false);
    // The button comes before the fields it opens.
    expect(
      toggle().compareDocumentPosition(fields()) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("says how many filters are applied beside the button, and nothing when there are none", async () => {
    await render("Applied: 2");
    expect(container.querySelector("p")?.textContent).toBe("Applied: 2");

    await render(null);
    expect(container.querySelector("p")).toBeNull();
  });

  it("says its height, open or closed, to the block it heads, which its rows read (WCAG 2.4.11)", async () => {
    vi.stubGlobal("innerHeight", 1000);
    await render();
    const block = container;
    expect(watched.map(({ target }) => target)).toEqual([block.firstElementChild]);

    await drawBar(72);
    expect(block.style.getPropertyValue("--work-bar")).toBe("72px");
    // The fields open on a phone: the bar grows, and the rows' scroll margin with it.
    await act(async () => toggle().click());
    await drawBar(371.4);
    expect(block.style.getPropertyValue("--work-bar")).toBe("372px");
    await act(async () => toggle().click());
    await drawBar(72);
    expect(block.style.getPropertyValue("--work-bar")).toBe("72px");

    // Gone with the bar: no stale height is left on the page.
    await act(async () => root.unmount());
    expect(block.style.getPropertyValue("--work-bar")).toBe("");
    expect(watched).toEqual([]);
    root = createRoot(container);
  });

  it("stays put only while it takes at most 40% of the screen's height, and scrolls away when taller", async () => {
    vi.stubGlobal("innerHeight", 844);
    await render();
    const block = container;

    await drawBar(72);
    expect(theBar().dataset.sticks).toBe("true");
    expect(block.style.getPropertyValue("--work-bar")).toBe("72px");
    // Open on a 844 px screen the fields make it 372 px, over 40%: it scrolls with the page, so
    // it covers no row and the rows keep no room for it.
    await act(async () => toggle().click());
    await drawBar(372);
    expect(theBar().dataset.sticks).toBe("false");
    expect(block.style.getPropertyValue("--work-bar")).toBe("0px");
    // A taller screen gives it room again: it stays put, and the rows clear its real height.
    vi.stubGlobal("innerHeight", 1000);
    await act(async () => window.dispatchEvent(new Event("resize")));
    expect(theBar().dataset.sticks).toBe("true");
    expect(block.style.getPropertyValue("--work-bar")).toBe("372px");
    // Closed again on a short screen (390 px, zoomed in): 72 px is within its share.
    vi.stubGlobal("innerHeight", 390);
    await act(async () => toggle().click());
    await drawBar(72);
    expect(theBar().dataset.sticks).toBe("true");
    expect(block.style.getPropertyValue("--work-bar")).toBe("72px");
    // The class that lets it go: plain flow, the whole height, no scroll of its own.
    expect(theBar().className.split(" ")).toEqual(
      expect.arrayContaining([
        "data-[sticks=false]:static",
        "data-[sticks=false]:max-h-none",
        "data-[sticks=false]:overflow-visible",
      ]),
    );
  });

  it("is brought back into view when it stops staying put above the screen, and only then", async () => {
    vi.stubGlobal("innerHeight", 390);
    await render();
    const scrolled = vi.fn();
    theBar().scrollIntoView = scrolled;

    await drawBar(72);
    // Opened in the middle of the list: too tall to stay put, and its place is above the screen.
    await act(async () => toggle().click());
    await drawBar(334, -900);
    expect(theBar().dataset.sticks).toBe("false");
    expect(scrolled).toHaveBeenCalledExactlyOnceWith({ block: "start" });
    // Opened at the top of the page, it is where it was: nothing moves.
    await act(async () => toggle().click());
    await drawBar(72);
    scrolled.mockClear();
    await act(async () => toggle().click());
    await drawBar(334, 120);
    expect(theBar().dataset.sticks).toBe("false");
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("stays under the top bar, over the page's whole width, and never taller than a phone", async () => {
    await render();
    const bar = container.firstElementChild?.className.split(" ") ?? [];
    expect(bar).toEqual(
      expect.arrayContaining([
        "sticky",
        "top-[3.5rem]",
        "md:-mx-8",
        "min-[90rem]:-mx-12",
        "min-[90rem]:px-12",
        "min-[120rem]:-mx-16",
        "min-[120rem]:px-16",
        "z-10",
        "bg-panel-canvas",
        "max-lg:max-h-[calc(100dvh-3.5rem)]",
        "max-lg:overflow-y-auto",
      ]),
    );
  });
});
