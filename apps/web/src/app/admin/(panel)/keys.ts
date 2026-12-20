/**
 * Whether the panel's keyboard shortcuts are on. They are single character keys (`g` then a
 * section's key, `?`), so the reader can turn them off (WCAG 2.1.4). A preference, kept in a
 * cookie like the icon rail (rail.ts), so the server draws the switch as it stands. Only "off"
 * is ever stored as such: with no cookie the shortcuts are on. Not in a "use client" file: the
 * layout reads the name on the server.
 */
export const KEYS_COOKIE = "jfi_keys";
export const KEYS_OFF = "0";
