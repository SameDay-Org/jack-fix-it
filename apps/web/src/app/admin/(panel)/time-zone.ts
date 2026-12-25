/**
 * The reader's time zone, kept in a cookie like the icon rail (rail.ts), so that the server writes a
 * time as the reader's browser will (local-time.tsx). It says how to format times and nothing else.
 * Not in a "use client" file: the layout reads it on the server.
 */
export const ZONE_COOKIE = "jfi_zone";

/**
 * How a zone's name looks: a letter first (`Intl` also takes an offset, "+05:30", which is no
 * zone), then letters, digits and `_ + - /`. Twice as long as any that exists, and no longer.
 */
const ZONE_NAME = /^[A-Za-z][A-Za-z0-9_+/-]{0,63}$/;

/** The zone that a cookie names, spelled as `Intl` spells it; UTC for anything that is no zone. */
export function toZone(value: string | undefined): string {
  if (!value || !ZONE_NAME.test(value)) return "UTC";
  try {
    return new Intl.DateTimeFormat("en-US", { timeZone: value }).resolvedOptions().timeZone;
  } catch {
    return "UTC";
  }
}
