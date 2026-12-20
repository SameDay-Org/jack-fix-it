// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { element } from "@/lib/test-helpers";

import { FilterBar } from "./filter-bar";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let container: HTMLDivElement;

beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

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

  it("stays under the top bar, over the page's whole width, and never taller than a phone", async () => {
    await render();
    const bar = container.firstElementChild?.className.split(" ") ?? [];
    expect(bar).toEqual(
      expect.arrayContaining([
        "sticky",
        "top-14",
        "z-10",
        "bg-panel-canvas",
        "max-lg:max-h-[calc(100dvh-3.5rem)]",
        "max-lg:overflow-y-auto",
      ]),
    );
  });
});
