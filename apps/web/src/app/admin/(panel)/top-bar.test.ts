// @vitest-environment jsdom
import { act, createElement, type AnchorHTMLAttributes, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { path, setLanguage } = vi.hoisted(() => ({
  path: { current: "/admin/queue" },
  setLanguage:
    vi.fn<(previous: { failed: boolean }, form: FormData) => Promise<{ failed: boolean }>>(),
}));

vi.mock("next/navigation", () => ({ usePathname: () => path.current }));
vi.mock("next/link", () => ({
  default: (props: AnchorHTMLAttributes<HTMLAnchorElement>) => createElement("a", props),
}));
vi.mock("../language/actions", () => ({ setLanguage }));

import { PanelCrumb, PanelUpdated } from "@/components/panel/shell-slots";
import { element } from "@/lib/test-helpers";

import { Breadcrumbs, type Crumb } from "./breadcrumbs";
import { ago, LastUpdated } from "./last-updated";
import { initials, LanguageSwitch, UserMenu } from "./user-menu";

const SECTIONS: Crumb[] = [
  { href: "/admin", exact: true, label: "Home" },
  { href: "/admin/queue", also: ["/admin/requests"], label: "Queue" },
  { href: "/admin/pros", label: "Pros" },
];

let root: Root;
let container: HTMLDivElement;

async function render(...elements: ReactElement[]): Promise<void> {
  await act(async () => root.render(createElement("div", null, ...elements)));
}

beforeEach(() => {
  path.current = "/admin/queue";
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.useRealTimers();
  setLanguage.mockReset();
});

describe("Breadcrumbs", () => {
  const crumbs = () =>
    createElement(Breadcrumbs, { key: "b", label: "You are here", sections: SECTIONS });
  const trail = () => [...container.querySelectorAll("nav li")].map((item) => item.textContent);
  const current = () => container.querySelector('[aria-current="page"]')?.textContent;

  it("names the section on the section's own page, as the current page and not a link", async () => {
    await render(crumbs());
    expect(container.querySelector("nav")?.getAttribute("aria-label")).toBe("You are here");
    expect(trail()).toEqual(["Queue"]);
    expect(current()).toBe("Queue");
    expect(container.querySelector("nav a")).toBeNull();
  });

  it("links back to the section from a record, before the page has named the record", async () => {
    path.current = "/admin/requests/2a7d0c4e-1111-4222-8333-944455556666";
    await render(crumbs());
    expect(trail()).toEqual(["Queue"]);
    expect(container.querySelector("nav a")?.getAttribute("href")).toBe("/admin/queue");
    expect(current()).toBeUndefined();
  });

  it("shows the record the page named after its section, and drops it when the page leaves", async () => {
    path.current = "/admin/requests/2a7d0c4e-1111-4222-8333-944455556666";
    await render(crumbs(), createElement(PanelCrumb, { key: "c", label: "JF-000124" }));
    expect(trail()).toEqual(["Queue", "JF-000124"]);
    expect(current()).toBe("JF-000124");
    // Cut with an ellipsis: an 80-character name cannot push the account menu off the bar.
    expect(container.querySelector('[aria-current="page"]')?.className).toContain("truncate");

    await render(crumbs());
    expect(trail()).toEqual(["Queue"]);
  });

  it("ignores a record's name on the section's own page", async () => {
    await render(crumbs(), createElement(PanelCrumb, { key: "c", label: "JF-000124" }));
    expect(trail()).toEqual(["Queue"]);
  });

  it("treats the home as its own address only, and says nothing for an unknown one", async () => {
    path.current = "/admin";
    await render(crumbs());
    expect(current()).toBe("Home");
    path.current = "/admin/session/busy";
    await render(crumbs());
    expect(container.querySelector("nav")).toBeNull();
  });
});

describe("LastUpdated", () => {
  it.each([
    [0, "en", "now"],
    [59_999, "en", "now"],
    [60_000, "en", "1 minute ago"],
    [59 * 60_000, "en", "59 minutes ago"],
    [60 * 60_000, "en", "1 hour ago"],
    [5 * 60_000, "es", "hace 5 minutos"],
    [0, "es", "ahora"],
    [-5_000, "en", "now"], // a clock a little behind the server's
  ])("says %d ms in %s as %s", (since, locale, words) => {
    expect(ago(since, locale)).toBe(words);
  });

  const WORDS = { live: "Live", reconnecting: "Reconnecting" };
  const indicator = () =>
    createElement(LastUpdated, { key: "u", locale: "en", text: "Updated {when}", words: WORDS });

  it("shows nothing on a page that does not say when it read its data", async () => {
    await render(indicator());
    expect(container.textContent).toBe("");
  });

  it("says when the page last read its data, and keeps the words true as time passes", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-20T12:00:05Z") });
    const at = "2026-12-20T12:00:00Z";
    await render(indicator(), createElement(PanelUpdated, { key: "p", at }));
    const time = container.querySelector("time");
    expect(time?.getAttribute("datetime")).toBe(at);
    expect(time?.textContent).toBe("Updated now");
    // The dot is decoration: the words carry the state.
    expect(container.querySelector("p > span")?.getAttribute("aria-hidden")).toBe("true");

    await act(async () => vi.advanceTimersByTime(3 * 60_000));
    expect(container.querySelector("time")?.textContent).toBe("Updated 3 minutes ago");
  });

  // The reading's time is the server's; "ago" is counted on the reader's clock from when the
  // reading arrived, so a clock that is ahead or behind does not age it.
  it.each([
    ["ahead of the server's", "2026-12-20T12:05:00Z"],
    ["behind the server's", "2026-12-20T11:55:00Z"],
  ])("says now for a reading that just arrived, with a clock %s", async (_name, clock) => {
    vi.useFakeTimers({ now: new Date(clock) });
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:00:00Z" }),
    );
    expect(container.querySelector("time")?.textContent).toBe("Updated now");
  });

  it("counts from when the reading reached the tab, when the page says it was not just now", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-20T14:00:00Z") });
    const receivedAt = new Date("2026-12-20T12:00:00Z").getTime();
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:00:00Z", receivedAt }),
    );
    expect(container.querySelector("time")?.textContent).toBe("Updated 2 hours ago");
  });

  it("starts again from now at each new reading, and the dot with it", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-20T12:00:00Z") });
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:00:00Z" }),
    );
    const dot = container.querySelector("p > span");
    await act(async () => vi.advanceTimersByTime(10 * 60_000));
    expect(container.querySelector("time")?.textContent).toBe("Updated 10 minutes ago");

    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:10:00Z" }),
    );
    expect(container.querySelector("time")?.textContent).toBe("Updated now");
    expect(container.querySelector("p > span")).not.toBe(dot); // made again: it pulses once more
  });

  it("stays as it was for a page that only says when it read: no word, hidden under 640 px", async () => {
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:00:00Z" }),
    );
    const label = container.querySelector("p");
    expect(label?.className).toBe(
      "hidden shrink-0 items-center gap-2 text-xs text-panel-muted sm:flex",
    );
    expect(label?.hasAttribute("title")).toBe(false);
    expect(container.querySelector('[role="status"]')).toBeNull();
    expect(container.querySelector("time")?.className).toBe("");
    expect(container.textContent).toBe("Updated now");
  });

  it("says Live at every width for a page that keeps itself current, with when it read as tooltip", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-20T12:00:00Z") });
    const at = "2026-12-20T12:00:00Z";
    await render(indicator(), createElement(PanelUpdated, { key: "p", at, live: "live" }));
    const label = container.querySelector("p");
    // No `hidden`: a phone sees it too, in the bar that stays at the top.
    expect(label?.className.split(" ")).toContain("flex");
    expect(label?.className.split(" ")).not.toContain("hidden");
    expect(label?.getAttribute("title")).toBe("Updated now");
    expect(container.querySelector('[role="status"]')?.textContent).toBe("Live");
    const dot = container.querySelector("p > span[aria-hidden]");
    expect(dot?.className).toContain("animate-panel-ping");
    expect(dot?.className).toContain("bg-panel-success");
    // For a screen reader the time is still said, in words.
    const time = container.querySelector("time");
    expect(time?.className).toBe("sr-only");
    expect(time?.getAttribute("datetime")).toBe(at);
    expect(time?.textContent).toBe("Updated now");
  });

  it("says Reconnecting when the page's reads fail: an amber dot that does not pulse, the data as old as it is", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-20T12:00:00Z") });
    const at = "2026-12-20T12:00:00Z";
    await render(indicator(), createElement(PanelUpdated, { key: "p", at, live: "live" }));
    await act(async () => vi.advanceTimersByTime(3 * 60_000));

    await render(indicator(), createElement(PanelUpdated, { key: "p", at, live: "reconnecting" }));
    const label = container.querySelector("p");
    expect(label?.className.split(" ")).toContain("flex");
    expect(label?.className.split(" ")).not.toContain("hidden");
    expect(container.querySelector('[role="status"]')?.textContent).toBe("Reconnecting");
    const dot = container.querySelector("p > span[aria-hidden]");
    expect(dot?.className).toContain("bg-panel-warning");
    expect(dot?.className).not.toContain("animate-panel-ping");
    // The state changed, not when the data was read: it is still three minutes old.
    expect(label?.getAttribute("title")).toBe("Updated 3 minutes ago");
    expect(container.querySelector("time")?.textContent).toBe("Updated 3 minutes ago");

    await render(indicator(), createElement(PanelUpdated, { key: "p", at, live: "live" }));
    expect(container.querySelector('[role="status"]')?.textContent).toBe("Live");
    expect(label?.getAttribute("title")).toBe("Updated 3 minutes ago");
  });

  it("drops the word when the page that keeps itself current leaves", async () => {
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:00:00Z", live: "live" }),
    );
    await render(indicator());
    expect(container.textContent).toBe("");
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "q", at: "2026-12-20T12:00:00Z" }),
    );
    expect(container.querySelector('[role="status"]')).toBeNull();
  });

  it("goes when the page that filled it leaves", async () => {
    await render(
      indicator(),
      createElement(PanelUpdated, { key: "p", at: "2026-12-20T12:00:00Z" }),
    );
    expect(container.querySelector("time")).not.toBeNull();
    await render(indicator());
    expect(container.querySelector("time")).toBeNull();
  });
});

describe("UserMenu", () => {
  it.each([
    ["Avery Stone", "AS"],
    ["Avery", "A"],
    ["María José de la Cruz", "MC"],
    ["staff.probe@example.com", "S"],
    ["  ", ""],
  ])("draws %s as %s", (name, letters) => {
    expect(initials(name)).toBe(letters);
  });

  const menu = (name = "Avery Stone") =>
    element(
      UserMenu,
      { key: "m", label: "Account", name },
      createElement("button", { type: "button" }, "Log out"),
    );
  const details = () => container.querySelector("details");
  const summary = () => container.querySelector<HTMLElement>("summary");

  it("is a native disclosure named for the account, closed at first", async () => {
    await render(menu());
    expect(details()?.open).toBe(false);
    expect(summary()?.getAttribute("aria-label")).toBe("Account: Avery Stone");
    expect(summary()?.textContent).toBe("ASAvery Stone");
  });

  it("cuts an 80-character name on the bar instead of pushing the page wide", async () => {
    await render(menu("N".repeat(80)));
    expect(summary()?.querySelector("span + span")?.className).toMatch(
      /\bmax-w-40\b.*\btruncate\b/,
    );
  });

  it("closes on Escape and gives the focus back to its button", async () => {
    await render(menu());
    const open = details();
    if (!open) throw new Error("no menu");
    open.open = true;
    const inside = open.querySelector<HTMLElement>("button");
    inside?.focus();
    await act(async () => {
      inside?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(open.open).toBe(false);
    expect(document.activeElement).toBe(summary());
  });

  it("closes when a click or the focus lands outside it, not inside", async () => {
    await render(menu(), createElement("button", { key: "o", id: "outside" }, "Elsewhere"));
    const open = details();
    const outside = container.querySelector<HTMLElement>("#outside");
    if (!open || !outside) throw new Error("no menu");

    open.open = true;
    open.querySelector("button")?.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    expect(open.open).toBe(true);
    outside.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    expect(open.open).toBe(false);

    open.open = true;
    outside.focus();
    expect(open.open).toBe(false);
  });
});

describe("LanguageSwitch", () => {
  const languages = [
    { value: "en", name: "English" },
    { value: "es", name: "Español" },
  ];
  const control = (locale = "en") =>
    createElement(LanguageSwitch, {
      key: "l",
      locale,
      label: "Language",
      languages,
      error: "The language did not change. Try again.",
    });
  const button = (value: string) =>
    container.querySelector<HTMLButtonElement>(`button[value="${value}"]`);

  it("names each language in its own language and presses the account's one", async () => {
    await render(control("es"));
    expect(container.querySelector('[role="group"]')?.getAttribute("aria-labelledby")).toBe(
      "panel-language",
    );
    expect(container.querySelector("#panel-language")?.textContent).toBe("Language");
    expect(button("en")?.textContent).toBe("English");
    expect(button("en")?.lang).toBe("en");
    expect(button("es")?.lang).toBe("es");
    expect(button("es")?.getAttribute("aria-pressed")).toBe("true");
    expect(button("en")?.getAttribute("aria-pressed")).toBe("false");
  });

  it("sends the other language to the account, and nothing for the one already set", async () => {
    setLanguage.mockResolvedValue({ failed: false });
    await render(control("en"));
    expect(button("en")?.type).toBe("button");
    expect(button("es")?.type).toBe("submit");
    expect(button("es")?.name).toBe("locale");

    await act(async () => button("es")?.click());
    expect(setLanguage).toHaveBeenCalledOnce();
    expect(setLanguage.mock.calls[0][1].get("locale")).toBe("es");
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("says so when the language did not change", async () => {
    setLanguage.mockResolvedValue({ failed: true });
    await render(control("en"));
    await act(async () => button("es")?.click());
    expect(container.querySelector('[role="alert"]')?.textContent).toBe(
      "The language did not change. Try again.",
    );
  });
});
