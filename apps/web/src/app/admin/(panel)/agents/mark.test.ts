// @vitest-environment jsdom
// @vitest-environment-options { "url": "http://localhost/admin/agents" }
import { afterEach, describe, expect, it, vi } from "vitest";

import { MARK_COOKIE, markOf, markRequests } from "./mark";

/** The page these tests run in, as Vitest hands it over. */
declare const jsdom: { reconfigure(settings: { url: string }): void };

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  document.cookie = `${MARK_COOKIE}=; Path=/admin/agents; Max-Age=0`;
  jsdom.reconfigure({ url: "http://localhost/admin/agents" });
});

describe("the mark of this browser's requests (#726)", () => {
  it("is higher each time, also at the same moment and when the clock is set back", () => {
    vi.useFakeTimers({ toFake: ["Date"], now: 1_790_000_000_000 });
    const marks = [markRequests(), markRequests()];
    vi.setSystemTime(1_780_000_000_000);
    marks.push(markRequests());
    expect(marks).toEqual([1_790_000_000_000, 1_790_000_000_001, 1_790_000_000_002]);
    expect(document.cookie).toBe(`${MARK_COOKIE}=1790000000002`);
  });

  it.each([
    ["https://panel.test", "; Secure"],
    // Next in development, without TLS: a browser would refuse a cookie that says Secure.
    ["http://localhost", ""],
  ])("goes with the team's page alone, until the browser closes: %s", (origin, secure) => {
    jsdom.reconfigure({ url: `${origin}/admin/agents` });
    const written = vi.spyOn(document, "cookie", "set");
    const mark = markRequests();
    // No Max-Age and no Expires: it is the session's.
    expect(written.mock.calls).toEqual([
      [`${MARK_COOKIE}=${mark}; Path=/admin/agents; SameSite=Lax${secure}`],
    ]);
    expect(document.cookie).toBe(`${MARK_COOKIE}=${mark}`);
  });

  it("is higher than one that another tab has set since, where the page can read it", () => {
    const other = markRequests() + 60_000;
    document.cookie = `${MARK_COOKIE}=${other}; Path=/admin/agents`;
    expect(markRequests()).toBe(other + 1);
  });

  it("goes with a request's page when that is where it is set, and not with the team's", () => {
    jsdom.reconfigure({ url: "https://panel.test/admin/requests/r1" });
    const written = vi.spyOn(document, "cookie", "set");
    const marks = [markRequests("/admin/requests"), markRequests("/admin/requests")];
    expect(marks[1]).toBeGreaterThan(marks[0]!);
    expect(written.mock.calls[1]).toEqual([
      `${MARK_COOKIE}=${marks[1]}; Path=/admin/requests; SameSite=Lax; Secure`,
    ]);
    expect(document.cookie).toBe(`${MARK_COOKIE}=${marks[1]}`);
    jsdom.reconfigure({ url: "https://panel.test/admin/agents" });
    expect(document.cookie).toBe("");
  });

  describe("on a page that a link has opened, which cannot read the cookie it sends", () => {
    const LIST = 1_790_000_000_000;
    /** A page that is loaded from the server: its script knows of no mark yet. */
    const load = (url: string) => {
      jsdom.reconfigure({ url });
      vi.resetModules();
      return import("./mark");
    };

    it.each([
      ["is set back", -60_000, LIST + 1],
      ["stands still", 0, LIST + 1],
      ["goes on", 60_000, LIST + 60_000],
    ])("is higher than the list's that is on it when the clock %s", async (_, moved, next) => {
      const page = await load("http://localhost/admin/queue");
      document.cookie = `${MARK_COOKIE}=${LIST}; Path=/admin/requests`;
      expect(document.cookie).toBe("");
      vi.useFakeTimers({ toFake: ["Date"], now: LIST + moved });
      page.knowMark(LIST);
      // An older list, which Back brings, takes nothing away.
      page.knowMark(LIST - 5);
      const marks = [page.markRequests("/admin/requests"), page.markRequests("/admin/requests")];
      expect(marks).toEqual([next, next + 1]);
      jsdom.reconfigure({ url: "http://localhost/admin/requests/r1" });
      expect(document.cookie).toBe(`${MARK_COOKIE}=${next + 1}`);
      document.cookie = `${MARK_COOKIE}=; Path=/admin/requests; Max-Age=0`;
    });
  });

  it.each([undefined, "", "-5", "1.5", "1e9", "9".repeat(16), "x"])(
    "is older than any doubt when it is no mark: %s",
    (cookie) => {
      expect(markOf(cookie)).toBe(0);
    },
  );
});
