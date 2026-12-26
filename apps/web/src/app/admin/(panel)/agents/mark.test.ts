// @vitest-environment jsdom
// @vitest-environment-options { "url": "http://localhost/admin/agents" }
import { afterEach, describe, expect, it, vi } from "vitest";

import { MARK_COOKIE, markOf, markRequests } from "./mark";

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  document.cookie = `${MARK_COOKIE}=; Path=/admin/agents; Max-Age=0`;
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

  it("goes with the team's page alone, for as long as the browser is open", () => {
    const written = vi.spyOn(document, "cookie", "set");
    const mark = markRequests();
    expect(written.mock.calls).toEqual([
      [`${MARK_COOKIE}=${mark}; Path=/admin/agents; SameSite=Lax`],
    ]);
  });

  it.each([undefined, "", "-5", "1.5", "1e9", "9".repeat(16), "x"])(
    "is older than any doubt when it is no mark: %s",
    (cookie) => {
      expect(markOf(cookie)).toBe(0);
    },
  );
});
