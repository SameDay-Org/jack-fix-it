"use client";

import { createContext, use, useEffect, useSyncExternalStore, type ReactNode } from "react";

import { remember } from "./shell-frame";
import { toZone, ZONE_COOKIE } from "./time-zone";

/** Date, time and the zone's short name: a time without its zone reads differently on each desk. */
function format(iso: string, locale: string, timeZone?: string): string {
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
    timeZone,
  }).format(new Date(iso));
}

/** The day, year, hour and minute in such a text: the zone's name, which may have a number too, is after them. */
function numbers(text: string | null): string | undefined {
  return text?.match(/\d+/g)?.slice(0, 4).join(" ");
}

const subscribe = () => () => {};

const Zone = createContext("UTC");

/**
 * The zone in which the server writes the times under it: the reader's, from the cookie that this
 * browser left (time-zone.ts). It is left again on every load, for a reader who moves to another.
 */
export function ReaderZone({ zone, children }: { zone: string; children: ReactNode }) {
  useEffect(() => {
    remember(ZONE_COOKIE, toZone(new Intl.DateTimeFormat().resolvedOptions().timeZone));
  }, []);
  return <Zone value={zone}>{children}</Zone>;
}

/**
 * A moment in the reader's own time zone, in the server's HTML too (`ReaderZone`): a text that got
 * longer as the browser took over could take a second line and move the page (#931). The browser
 * still puts its own text in where the server does not know the zone yet (no cookie, or the reader
 * has moved), or has another hour for it (its rules for a zone may be older). Another spelling of
 * the same time stays: browsers do not all format a date exactly as Node does (the space before
 * AM/PM, "GMT+0" for "GMT"). So a difference in this text while the browser takes over is expected,
 * not a hydration error.
 */
export function LocalTime({ iso, locale }: { iso: string; locale: string }) {
  const zone = use(Zone);
  const text = useSyncExternalStore(
    subscribe,
    () => format(iso, locale),
    () => format(iso, locale, zone),
  );
  return (
    <time
      dateTime={iso}
      suppressHydrationWarning
      ref={(time) => {
        // React keeps the server's text where the two differ: right for a spelling, not for an hour.
        if (time && numbers(time.textContent) !== numbers(text)) time.textContent = text;
      }}
    >
      {text}
    </time>
  );
}
