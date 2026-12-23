/** The seconds between two reads of the open board when HOME_REFRESH_SECONDS does not say. */
const DEFAULT_REFRESH_SECONDS = 10;
/** The seconds between two slow reads when HOME_REFRESH_MAX_SECONDS does not say. */
const DEFAULT_MAX_SECONDS = 60;

/**
 * The most seconds a setting may ask for: a browser's timer holds at most 2,147,483,647 ms
 * (about 24.8 days) and fires at once when asked for more, so a longer interval would read
 * the board without a pause (#844).
 */
export const LONGEST_SECONDS = Math.floor((2 ** 31 - 1) / 1000);

/**
 * A setting in whole seconds above zero, else its default. One above LONGEST_SECONDS is cut
 * to it, not ignored: whoever types 30 days means "almost never", which the limit still is
 * and the default is not.
 */
function seconds(name: "HOME_REFRESH_SECONDS" | "HOME_REFRESH_MAX_SECONDS", fallback: number) {
  const value = Number(process.env[name]);
  if (!Number.isInteger(value) || value <= 0) return fallback;
  return Math.min(value, LONGEST_SECONDS);
}

/**
 * How often the open board reads itself again: every HOME_REFRESH_SECONDS while its tab is
 * shown and its reads succeed ("ok"); every HOME_REFRESH_MAX_SECONDS, never sooner, after a
 * read that failed and while the tab is hidden ("failed"), so an API that is down is not asked
 * again every few seconds (#790, Vault N4) and a tab left in the background reads slowly.
 * Neither is ever more than a browser's timer holds (LONGEST_SECONDS).
 */
export function homeRefreshMs(read: "ok" | "failed"): number {
  const every = seconds("HOME_REFRESH_SECONDS", DEFAULT_REFRESH_SECONDS);
  if (read === "ok") return every * 1000;
  return Math.max(every, seconds("HOME_REFRESH_MAX_SECONDS", DEFAULT_MAX_SECONDS)) * 1000;
}
