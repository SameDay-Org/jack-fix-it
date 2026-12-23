import { afterEach, describe, expect, it, vi } from "vitest";

import { homeRefreshMs } from "./config";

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

  it("never reads sooner after a failed read than after one that worked", () => {
    vi.stubEnv("HOME_REFRESH_SECONDS", "90");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "60");
    expect(homeRefreshMs("failed")).toBe(90_000);
  });
});
