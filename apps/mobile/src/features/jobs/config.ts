/** How the ongoing job keeps itself fresh and words its arrival time, read once at startup. */
export type JobsConfig = {
  /** How often a focused job screen asks again while the job moves (no push yet, #65). */
  readonly pollMs: number;
  /** Below this many minutes to the ETA, the arrival time also reads as "in 12 min". */
  readonly etaCloseMinutes: number;
  /** At or below this many minutes to the ETA, the arrival reads as "any minute now". */
  readonly etaDueMinutes: number;
};

export const DEFAULT_POLL_SECONDS = 15;
export const DEFAULT_ETA_CLOSE_MINUTES = 60;
export const DEFAULT_ETA_DUE_MINUTES = 5;
const MS_PER_SECOND = 1000;

/** No poll setting waits longer than an hour: anything above is a typo, not a choice. */
export const MAX_POLL_SECONDS = 3600;

/**
 * A poll interval in milliseconds from a setting in whole seconds. A poll is optional tuning, so a
 * bad value never stops the app at startup: empty, non-numeric, fractional, zero, negative or over
 * `MAX_POLL_SECONDS` falls back to `fallbackSeconds`.
 */
export function pollIntervalMs(raw: string | undefined, fallbackSeconds: number): number {
  const text = raw?.trim() ?? "";
  const seconds = /^\d+$/.test(text) ? Number(text) : Number.NaN;
  const valid = Number.isInteger(seconds) && seconds > 0 && seconds <= MAX_POLL_SECONDS;
  return (valid ? seconds : fallbackSeconds) * MS_PER_SECOND;
}

export function positiveWhole(raw: string | undefined, fallback: number, name: string): number {
  const value = raw ? Number(raw) : fallback;
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} must be a positive whole number`);
  }
  return value;
}

/** Validates the raw environment values. Pure, so tests can cover every branch. */
export function readJobsConfig(raw: {
  pollSeconds: string | undefined;
  etaCloseMinutes: string | undefined;
  etaDueMinutes?: string | undefined;
}): JobsConfig {
  const etaCloseMinutes = positiveWhole(
    raw.etaCloseMinutes,
    DEFAULT_ETA_CLOSE_MINUTES,
    "EXPO_PUBLIC_JOB_ETA_CLOSE_MINUTES",
  );
  const etaDueMinutes = positiveWhole(
    raw.etaDueMinutes,
    DEFAULT_ETA_DUE_MINUTES,
    "EXPO_PUBLIC_JOB_ETA_DUE_MINUTES",
  );
  return {
    pollMs: pollIntervalMs(raw.pollSeconds, DEFAULT_POLL_SECONDS),
    etaCloseMinutes,
    etaDueMinutes,
  };
}

// Literal `process.env.EXPO_PUBLIC_*` reads: Metro inlines them at build time.
export const jobsConfig: JobsConfig = readJobsConfig({
  pollSeconds: process.env.EXPO_PUBLIC_JOB_POLL_SECONDS,
  etaCloseMinutes: process.env.EXPO_PUBLIC_JOB_ETA_CLOSE_MINUTES,
  etaDueMinutes: process.env.EXPO_PUBLIC_JOB_ETA_DUE_MINUTES,
});
