/**
 * The icon rail is a preference, kept in a cookie so the server draws the sidebar collapsed on
 * the first paint. Not in a "use client" file: the layout reads the name on the server, where
 * a client file's exports are only references.
 */
export const RAIL_COOKIE = "jfi_rail";
export const RAIL_ON = "1";
