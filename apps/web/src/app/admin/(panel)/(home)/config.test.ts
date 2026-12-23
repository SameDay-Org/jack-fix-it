import { afterEach, describe, expect, it, vi } from "vitest";

import { homeRefreshMs, LONGEST_SECONDS } from "./config";

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("how often the home board reads itself again (#778)", () => {
  it("is every 10 s, and every 60 s after a failed read, when nothing says otherwise", () => {
    vi.stubEnv("HOME_REFRESH_SECONDS", "");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "");
    expect(homeRefreshMs("ok")).toBe(10_000);
    expect(homeRefreshMs("failed")).toBe(60_000);
  });

  it("follows its settings", () => {
    vi.stubEnv("HOME_REFRESH_SECONDS", "15");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "120");
    expect(homeRefreshMs("ok")).toBe(15_000);
    expect(homeRefreshMs("failed")).toBe(120_000);
  });

  it("ignores a setting that is not a whole number of seconds above zero", () => {
    for (const value of ["0", "-5", "2.5", "soon"]) {
      vi.stubEnv("HOME_REFRESH_SECONDS", value);
      vi.stubEnv("HOME_REFRESH_MAX_SECONDS", value);
      expect(homeRefreshMs("ok")).toBe(10_000);
      expect(homeRefreshMs("failed")).toBe(60_000);
    }
  });

  it("cuts a setting over what a browser's timer holds to the longest it holds (#844)", () => {
    // 2,147,483,647 ms is the longest wait of a browser's timer: asked for more, it fires at once.
    expect(LONGEST_SECONDS).toBe(2_147_483);
    for (const value of ["2147484", "2592000", "99999999999999999999"]) {
      vi.stubEnv("HOME_REFRESH_SECONDS", value);
      vi.stubEnv("HOME_REFRESH_MAX_SECONDS", value);
      expect(homeRefreshMs("ok")).toBe(2_147_483_000);
      expect(homeRefreshMs("failed")).toBe(2_147_483_000);
    }
    // 30 days for the slow reads alone, as someone types it to mean "almost never".
    vi.stubEnv("HOME_REFRESH_SECONDS", "10");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "2592000");
    expect(homeRefreshMs("ok")).toBe(10_000);
    expect(homeRefreshMs("failed")).toBe(2_147_483_000);
    expect(homeRefreshMs("failed")).toBeLessThanOrEqual(2 ** 31 - 1);
  });

  it("keeps the longest setting a browser's timer holds as it is", () => {
    vi.stubEnv("HOME_REFRESH_SECONDS", "2147483");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "2147483");
    expect(homeRefreshMs("ok")).toBe(2_147_483_000);
    expect(homeRefreshMs("failed")).toBe(2_147_483_000);
  });

  it("never reads sooner after a failed read than after one that worked", () => {
    vi.stubEnv("HOME_REFRESH_SECONDS", "90");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "60");
    expect(homeRefreshMs("failed")).toBe(90_000);
  });
});
