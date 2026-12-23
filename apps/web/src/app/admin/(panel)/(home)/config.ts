/** The seconds between two reads of the open board when HOME_REFRESH_SECONDS does not say. */
const DEFAULT_REFRESH_SECONDS = 10;
/** The seconds between two slow reads when HOME_REFRESH_MAX_SECONDS does not say. */
const DEFAULT_MAX_SECONDS = 60;

function seconds(name: "HOME_REFRESH_SECONDS" | "HOME_REFRESH_MAX_SECONDS", fallback: number) {
  const value = Number(process.env[name]);
  return Number.isInteger(value) && value > 0 ? value : fallback;
}

/**
 * How often the open board reads itself again: every HOME_REFRESH_SECONDS while its tab is
 * shown and its reads succeed ("ok"); every HOME_REFRESH_MAX_SECONDS, never sooner, after a
 * read that failed and while the tab is hidden ("failed"), so an API that is down is not asked
 * again every few seconds (#790, Vault N4) and a tab left in the background reads slowly.
 */
export function homeRefreshMs(read: "ok" | "failed"): number {
  const every = seconds("HOME_REFRESH_SECONDS", DEFAULT_REFRESH_SECONDS);
  if (read === "ok") return every * 1000;
  return Math.max(every, seconds("HOME_REFRESH_MAX_SECONDS", DEFAULT_MAX_SECONDS)) * 1000;
}
