// @vitest-environment jsdom
import { act, createElement, Fragment, StrictMode, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { READER_COOKIE } from "@/lib/reader";

import { DropKeptPages, KeptPages } from "./kept-pages";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const LIST = "/admin/support";
const reload = vi.fn();
const fetchMock = vi.fn<typeof fetch>();
/** Stands in for the router's own listener, which draws a kept page. */
const router = vi.fn();
let root: Root;

/** What the browser's cookies are now, as a script reads them. */
function cookies(value: string): void {
  vi.spyOn(document, "cookie", "get").mockReturnValue(value);
}
const signedIn = (value: string) => cookies(`jfi_zone=UTC; ${READER_COOKIE}=${value}; jfi_rail=1`);

/** The panel as it is drawn for a sign-in, with what the page in it says. */
function draw(reader: string | null, page: ReactNode = null, outer: typeof Fragment = Fragment) {
  act(() => root.render(createElement(outer, null, createElement(KeptPages, { reader }), page)));
}

/** Back or Forward to an address: what the browser did, a kept page of the router or a new load. */
function traverse(path = LIST, state: unknown = { __NA: true }): "kept" | "loaded" {
  vi.stubGlobal("location", { pathname: path, reload });
  router.mockClear();
  reload.mockClear();
  act(() => void window.dispatchEvent(new PopStateEvent("popstate", { state })));
  expect(router.mock.calls.length + reload.mock.calls.length).toBe(1);
  return reload.mock.calls.length > 0 ? "loaded" : "kept";
}

// Here before the panel's own, for good: the rule comes first all the same.
window.addEventListener("popstate", router);

beforeEach(() => {
  root = createRoot(document.createElement("div"));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  act(() => root.unmount());
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("the pages that the router keeps (#1017)", () => {
  it("are shown again, with no load, while the sign-in is the one they were read in", () => {
    signedIn("one");
    draw("one");

    for (const path of ["/admin", LIST, `${LIST}/1`, LIST]) expect(traverse(path)).toBe("kept");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["another sign-in", `jfi_zone=UTC; ${READER_COOKIE}=two`],
    ["a longer value", `${READER_COOKIE}=one2`],
    ["a shorter value", `${READER_COOKIE}=on`],
    ["no such cookie", "jfi_zone=UTC"],
    ["no cookie at all", ""],
    ["an empty cookie", `${READER_COOKIE}=; jfi_zone=UTC`],
    ["a cookie whose name only ends like it", `x${READER_COOKIE}=one`],
    ["a value in another cookie", `jfi_zone=${READER_COOKIE}=one`],
  ])("are not with %s: the address is loaded, and the router hears nothing", (_, now) => {
    signedIn("one");
    draw("one");
    cookies(now);

    expect(traverse()).toBe("loaded");
    expect(traverse("/admin")).toBe("loaded");
  });

  it("are heard of by nobody else on the window then, also not by who looks first", () => {
    const first = vi.fn();
    signedIn("one");
    draw("one");
    window.addEventListener("popstate", first, true);
    expect(traverse()).toBe("kept");
    expect(first).toHaveBeenCalledTimes(1);

    signedIn("two");
    expect(traverse()).toBe("loaded");
    expect(first).toHaveBeenCalledTimes(1);
    window.removeEventListener("popstate", first, true);
  });

  it("are not what a jump inside the page is about: nothing is loaded, whoever signed in", () => {
    for (const reader of ["one", null]) {
      cookies("");
      draw(reader);
      expect(traverse(LIST, null)).toBe("kept");
      expect(traverse(LIST)).toBe("loaded");
    }
  });

  it.each([null, ""])("are not when the panel was drawn for no sign-in (%j)", (reader) => {
    for (const now of ["", `${READER_COOKIE}=`, `${READER_COOKIE}=one`, `${READER_COOKIE}=null`]) {
      cookies(now);
      draw(reader);
      expect(traverse(), now).toBe("loaded");
    }
  });

  it("go by the sign-in that the panel was last drawn for", () => {
    signedIn("one");
    draw("one");
    signedIn("two");
    expect(traverse()).toBe("loaded");

    draw("two");
    expect(traverse()).toBe("kept");

    signedIn("one");
    expect(traverse()).toBe("loaded");
  });

  it("are not once a page said that something is not the reader's, until a new load", () => {
    signedIn("one");
    draw("one");
    draw("one", createElement(DropKeptPages));
    expect(traverse()).toBe("loaded");

    // Another page since then, and the same one drawn again: those before it are still there.
    draw("one");
    expect(traverse()).toBe("loaded");
    expect(traverse("/admin")).toBe("loaded");

    // All of it drawn for a new sign-in, which takes what was kept away.
    signedIn("two");
    draw("two");
    expect(traverse()).toBe("kept");
  });

  it("are not once the panel was left, and a page outside the panel is no matter of it", () => {
    signedIn("one");
    draw("one");
    act(() => root.render(null));

    expect(traverse()).toBe("loaded");
    expect(traverse("/admin")).toBe("loaded");
    for (const path of ["/", "/es", "/request", "/administration", "/es/admin"]) {
      expect(traverse(path), path).toBe("kept");
    }
    cookies("");
    expect(traverse("/")).toBe("kept");
  });

  it("are left alone while a page is only open: no load and no request, whoever signs in", () => {
    vi.useFakeTimers();
    vi.stubGlobal("location", { pathname: LIST, reload });
    signedIn("one");
    draw("one");
    signedIn("two");
    act(() => {
      for (const name of ["focus", "pageshow", "online"]) window.dispatchEvent(new Event(name));
      document.dispatchEvent(new Event("visibilitychange"));
      vi.advanceTimersByTime(3_600_000);
    });

    expect(reload).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("go by the same rule in development, where React runs each effect twice", () => {
    signedIn("one");
    draw("one", null, StrictMode as unknown as typeof Fragment);

    expect(traverse()).toBe("kept");
    signedIn("two");
    expect(traverse()).toBe("loaded");
  });
});
