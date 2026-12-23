/** The seconds between two reads of the open board when HOME_REFRESH_SECONDS does not say. */
const DEFAULT_REFRESH_SECONDS = 10;
/** The seconds between two reads after a failed one when HOME_REFRESH_MAX_SECONDS does not say. */
const DEFAULT_MAX_SECONDS = 60;

function seconds(name: "HOME_REFRESH_SECONDS" | "HOME_REFRESH_MAX_SECONDS", fallback: number) {
  const value = Number(process.env[name]);
  return Number.isInteger(value) && value > 0 ? value : fallback;
}

/**
 * How often the open board reads itself again: every HOME_REFRESH_SECONDS while its reads
 * succeed; after a read that failed, every HOME_REFRESH_MAX_SECONDS (never sooner), so an API
 * that is down is not asked again every few seconds (#790, Vault N4).
 */
export function homeRefreshMs(read: "ok" | "failed"): number {
  const every = seconds("HOME_REFRESH_SECONDS", DEFAULT_REFRESH_SECONDS);
  if (read === "ok") return every * 1000;
  return Math.max(every, seconds("HOME_REFRESH_MAX_SECONDS", DEFAULT_MAX_SECONDS)) * 1000;
}
