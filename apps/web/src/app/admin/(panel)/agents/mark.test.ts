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

  it.each([undefined, "", "-5", "1.5", "1e9", "9".repeat(16), "x"])(
    "is older than any doubt when it is no mark: %s",
    (cookie) => {
      expect(markOf(cookie)).toBe(0);
    },
  );
});
