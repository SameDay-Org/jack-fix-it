"use client";

import { useSyncExternalStore } from "react";

import { useShellSlots } from "@/components/panel/shell-slots";

/** How often the words are checked against the clock. */
const TICK_MS = 10_000;

function subscribe(listener: () => void): () => void {
  const timer = setInterval(listener, TICK_MS);
  return () => clearInterval(timer);
}

/** "now", "2 minutes ago", "3 hours ago" in the reader's language. */
export function ago(sinceMs: number, locale: string): string {
  const format = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  const minutes = Math.floor(Math.max(0, sinceMs) / 60_000);
  if (minutes < 1) return format.format(0, "second");
  if (minutes < 60) return format.format(-minutes, "minute");
  return format.format(-Math.floor(minutes / 60), "hour");
}

/**
 * When the open page last read its data, for a page that reads it again by itself
 * (`PanelUpdated`); nothing on any other page. The dot pulses once at each new reading.
 */
export function LastUpdated({
  locale,
  text,
}: {
  locale: string;
  /** "Updated {when}". */
  text: string;
}) {
  const { updatedAt, receivedAt } = useShellSlots();
  const tick = useSyncExternalStore(
    subscribe,
    () => Math.floor(Date.now() / TICK_MS),
    () => 0,
  );
  if (!updatedAt || receivedAt === null) return null;
  const since = tick * TICK_MS + TICK_MS - receivedAt;

  return (
    <p className="hidden shrink-0 items-center gap-2 text-xs text-panel-muted sm:flex">
      <span
        key={updatedAt}
        aria-hidden
        className="size-2 animate-panel-ping rounded-pill bg-panel-success"
      />
      <time dateTime={updatedAt}>{text.replace("{when}", ago(since, locale))}</time>
    </p>
  );
}
