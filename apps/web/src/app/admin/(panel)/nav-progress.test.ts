// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const route = vi.hoisted(() => ({ pathname: "/admin/queue", search: "" }));

vi.mock("next/navigation", () => ({
  usePathname: () => route.pathname,
  useSearchParams: () => new URLSearchParams(route.search),
}));

import {
  beginNavigation,
  endNavigation,
  NavProgress,
  progressPhase,
  PROGRESS_DELAY_MS,
  PROGRESS_FADE_MS,
  PROGRESS_GIVE_UP_MS,
  startsNavigation,
} from "./nav-progress";

const HERE = { origin: "https://panel.test", pathname: "/admin/queue", search: "?tab=urgent" };

function click(href: string, extra: Partial<MouseEventInit> = {}, attributes = "") {
  const holder = document.createElement("div");
  holder.innerHTML = `<a href="${href}" ${attributes}><span>Pros</span></a>`;
  const target = holder.querySelector("span");
  return {
    button: 0,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    altKey: false,
    target,
    ...extra,
  };
}

beforeEach(() => vi.useFakeTimers());

afterEach(() => {
  // Back to idle, whatever the test left.
  beginNavigation();
  endNavigation();
  vi.advanceTimersByTime(PROGRESS_FADE_MS);
  vi.useRealTimers();
});

describe("startsNavigation", () => {
  it("is a plain left click on a link to another page of the panel", () => {
    expect(startsNavigation(click("https://panel.test/admin/pros"), HERE)).toBe(true);
    expect(startsNavigation(click("https://panel.test/admin/queue?tab=new"), HERE)).toBe(true);
    expect(startsNavigation(click("https://panel.test/admin/queue"), HERE)).toBe(true);
  });

  it("is not a click that stays on the page: the same address, or only another #fragment", () => {
    expect(startsNavigation(click("https://panel.test/admin/queue?tab=urgent"), HERE)).toBe(false);
    expect(startsNavigation(click("https://panel.test/admin/queue?tab=urgent#top"), HERE)).toBe(
      false,
    );
  });

  it.each([
    ["a new tab by Ctrl", { ctrlKey: true }],
    ["a new tab by Cmd", { metaKey: true }],
    ["a new window by Shift", { shiftKey: true }],
    ["a download by Alt", { altKey: true }],
    ["the middle button", { button: 1 }],
  ])("is not %s", (_name, extra) => {
    expect(startsNavigation(click("https://panel.test/admin/pros", extra), HERE)).toBe(false);
  });

  it("is not a link that opens elsewhere, a download or another site", () => {
    const to = "https://panel.test/admin/pros/1/files/2";
    expect(startsNavigation(click(to, {}, 'target="_blank"'), HERE)).toBe(false);
    expect(startsNavigation(click(to, {}, "download"), HERE)).toBe(false);
    expect(startsNavigation(click("https://example.com/admin/pros"), HERE)).toBe(false);
    expect(startsNavigation(click(to, {}, 'target="_self"'), HERE)).toBe(true);
  });

  it("is not a click on something that is no link", () => {
    expect(
      startsNavigation({ ...click("/x"), target: document.createElement("button") }, HERE),
    ).toBe(false);
    expect(startsNavigation({ ...click("/x"), target: null }, HERE)).toBe(false);
  });
});

describe("the bar's phases", () => {
  it("shows nothing for a page that arrives within PROGRESS_DELAY_MS", () => {
    beginNavigation();
    vi.advanceTimersByTime(PROGRESS_DELAY_MS - 1);
    expect(progressPhase()).toBe("idle");
    endNavigation();
    vi.advanceTimersByTime(PROGRESS_GIVE_UP_MS);
    expect(progressPhase()).toBe("idle");
  });

  it("loads, completes when the page arrives, then fades away", () => {
    beginNavigation();
    vi.advanceTimersByTime(PROGRESS_DELAY_MS);
    expect(progressPhase()).toBe("loading");
    endNavigation();
    expect(progressPhase()).toBe("done");
    vi.advanceTimersByTime(PROGRESS_FADE_MS - 1);
    expect(progressPhase()).toBe("done");
    vi.advanceTimersByTime(1);
    expect(progressPhase()).toBe("idle");
  });

  // The address changes and the navigation settles: both say that the page arrived.
  it("fades away all the same when it is told twice that the page arrived", () => {
    beginNavigation();
    vi.advanceTimersByTime(PROGRESS_DELAY_MS);
    endNavigation();
    endNavigation();
    expect(progressPhase()).toBe("done");
    vi.advanceTimersByTime(PROGRESS_FADE_MS);
    expect(progressPhase()).toBe("idle");
  });

  it("does not stay on for a navigation that never arrives", () => {
    beginNavigation();
    vi.advanceTimersByTime(PROGRESS_GIVE_UP_MS - 1);
    expect(progressPhase()).toBe("loading");
    vi.advanceTimersByTime(1);
    expect(progressPhase()).toBe("done");
  });

  it("starts over when another navigation begins while it fades", () => {
    beginNavigation();
    vi.advanceTimersByTime(PROGRESS_DELAY_MS);
    endNavigation();
    beginNavigation();
    expect(progressPhase()).toBe("idle");
    vi.advanceTimersByTime(PROGRESS_FADE_MS);
    expect(progressPhase()).toBe("loading");
  });
});

describe("NavProgress", () => {
  let root: Root;
  let container: HTMLDivElement;
  const bar = () => container.querySelector<HTMLElement>("[data-progress]");

  beforeEach(async () => {
    route.pathname = "/admin/queue";
    route.search = "";
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    await act(async () => root.render(createElement(NavProgress)));
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  it("is decoration that never takes a click", () => {
    expect(bar()?.dataset.progress).toBe("idle");
    const holder = bar()?.parentElement;
    expect(holder?.getAttribute("aria-hidden")).toBe("true");
    expect(holder?.className).toContain("pointer-events-none");
  });

  it("rests at full width and invisible, so with no animation it is a still line", () => {
    const classes = bar()?.className.split(" ") ?? [];
    expect(classes).toContain("opacity-0");
    expect(classes).toContain("data-[progress=loading]:opacity-100");
    expect(classes).toContain("data-[progress=loading]:animate-panel-progress");
    expect(classes.some((name) => /^(scale|w)-/.test(name))).toBe(false);
  });

  it("starts on a click on a link to another page and completes when the page changes", async () => {
    const link = Object.assign(document.createElement("a"), { href: "/admin/pros" });
    link.addEventListener("click", (event) => event.preventDefault());
    document.body.append(link);
    await act(async () => {
      link.click();
      vi.advanceTimersByTime(PROGRESS_DELAY_MS);
    });
    expect(bar()?.dataset.progress).toBe("loading");

    route.pathname = "/admin/pros";
    await act(async () => root.render(createElement(NavProgress)));
    expect(bar()?.dataset.progress).toBe("done");
    await act(async () => vi.advanceTimersByTime(PROGRESS_FADE_MS));
    expect(bar()?.dataset.progress).toBe("idle");
    link.remove();
  });

  it("completes when only the query changes: a filter, a tab", async () => {
    await act(async () => {
      beginNavigation();
      vi.advanceTimersByTime(PROGRESS_DELAY_MS);
    });
    route.search = "tab=urgent";
    await act(async () => root.render(createElement(NavProgress)));
    expect(bar()?.dataset.progress).toBe("done");
  });
});
