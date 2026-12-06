import {
  appVariantOf,
  DEFAULT_ETA_CLOSE_MINUTES,
  DEFAULT_ETA_DUE_MINUTES,
  DEFAULT_POLL_SECONDS,
  MAX_POLL_SECONDS,
  pollIntervalMs,
  readJobsConfig,
} from "../config";

describe("readJobsConfig", () => {
  it("defaults to a 15 s poll and a 60 min countdown window", () => {
    expect(DEFAULT_POLL_SECONDS).toBe(15);
    expect(DEFAULT_ETA_CLOSE_MINUTES).toBe(60);
    expect(readJobsConfig({ pollSeconds: undefined, etaCloseMinutes: undefined })).toEqual({
      pollMs: 15_000,
      etaCloseMinutes: 60,
      etaDueMinutes: 5,
    });
  });

  it("an empty value counts as unset", () => {
    expect(readJobsConfig({ pollSeconds: "", etaCloseMinutes: "" })).toEqual({
      pollMs: 15_000,
      etaCloseMinutes: 60,
      etaDueMinutes: 5,
    });
  });

  it("takes valid overrides, the poll in seconds turned into milliseconds", () => {
    expect(readJobsConfig({ pollSeconds: "30", etaCloseMinutes: "45" })).toEqual({
      pollMs: 30_000,
      etaCloseMinutes: 45,
      etaDueMinutes: 5,
    });
    expect(readJobsConfig({ pollSeconds: "1", etaCloseMinutes: undefined })).toEqual({
      pollMs: 1_000,
      etaCloseMinutes: 60,
      etaDueMinutes: 5,
    });
  });

  // A poll is optional tuning: a bad value never stops the app (#481 r1).
  it.each(["0", "-5", "2.5", "abc", "15s", "3601", "Infinity", "NaN", " "])(
    "falls back to the 15 s poll for %j",
    (pollSeconds) => {
      expect(readJobsConfig({ pollSeconds, etaCloseMinutes: undefined })).toEqual({
        pollMs: 15_000,
        etaCloseMinutes: 60,
        etaDueMinutes: 5,
      });
    },
  );

  it("reads the 'any minute now' window, 5 min by default, and refuses a bad one", () => {
    expect(DEFAULT_ETA_DUE_MINUTES).toBe(5);
    expect(
      readJobsConfig({ pollSeconds: undefined, etaCloseMinutes: undefined, etaDueMinutes: "3" })
        .etaDueMinutes,
    ).toBe(3);
    expect(() =>
      readJobsConfig({ pollSeconds: undefined, etaCloseMinutes: undefined, etaDueMinutes: "0" }),
    ).toThrow("EXPO_PUBLIC_JOB_ETA_DUE_MINUTES");
  });

  it("takes a poll up to an hour, and falls back above it", () => {
    expect(pollIntervalMs(String(MAX_POLL_SECONDS), 15)).toBe(3_600_000);
    expect(pollIntervalMs(String(MAX_POLL_SECONDS + 1), 15)).toBe(15_000);
    expect(pollIntervalMs(" 20 ", 15)).toBe(20_000);
  });

  it("loads with a bad poll set, on the default", () => {
    const saved = process.env.EXPO_PUBLIC_JOB_POLL_SECONDS;
    process.env.EXPO_PUBLIC_JOB_POLL_SECONDS = "bad";
    try {
      jest.isolateModules(() => {
        const { jobsConfig } = jest.requireActual<typeof import("../config")>("../config");
        expect(jobsConfig.pollMs).toBe(15_000);
      });
    } finally {
      if (saved === undefined) delete process.env.EXPO_PUBLIC_JOB_POLL_SECONDS;
      else process.env.EXPO_PUBLIC_JOB_POLL_SECONDS = saved;
    }
  });

  it.each(["0", "-1", "0.5", "soon"])("refuses a countdown window of %j", (etaCloseMinutes) => {
    expect(() => readJobsConfig({ pollSeconds: undefined, etaCloseMinutes })).toThrow(
      "EXPO_PUBLIC_JOB_ETA_CLOSE_MINUTES must be a positive whole number",
    );
  });
});

describe("appVariantOf (#597: the build whose APNs topic a Live Activity token uses)", () => {
  it.each(["development", "preview", "production"] as const)("reads %s from extra", (variant) => {
    expect(appVariantOf({ eas: { projectId: "project" }, appVariant: variant })).toBe(variant);
  });

  it.each([
    ["no extra", undefined],
    ["null extra", null],
    ["no appVariant", { eas: { projectId: "project" } }],
    ["an unknown variant", { appVariant: "staging" }],
    ["a variant that is not a string", { appVariant: 1 }],
  ])("is null for %s, never a guess", (_case, extra) => {
    expect(appVariantOf(extra)).toBeNull();
  });
});
