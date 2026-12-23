"use client";

import { useSyncExternalStore } from "react";

import { type LiveState, useShellSlots } from "@/components/panel/shell-slots";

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
 *
 * A page that keeps itself current in the browser also says how that is going (#778): the bar
 * then shows a word at every width, "Live" beside the green dot, or "Reconnecting" beside an
 * amber one that does not pulse while what shows may be old; "Updated 2 minutes ago" is its
 * tooltip and what a screen reader is told. The word is a status: a change of it is announced.
 */
export function LastUpdated({
  locale,
  text,
  words,
}: {
  locale: string;
  /** "Updated {when}". */
  text: string;
  /** The word for each state of a page that keeps itself current. */
  words: Record<LiveState, string>;
}) {
  const { updatedAt, receivedAt, live } = useShellSlots();
  const tick = useSyncExternalStore(
    subscribe,
    () => Math.floor(Date.now() / TICK_MS),
    () => 0,
  );
  if (!updatedAt || receivedAt === null) return null;
  const since = tick * TICK_MS + TICK_MS - receivedAt;
  const updated = text.replace("{when}", ago(since, locale));

  if (live === null) {
    return (
      <p className="hidden shrink-0 items-center gap-2 text-xs text-panel-muted sm:flex">
        <span
          key={updatedAt}
          aria-hidden
          className="size-2 animate-panel-ping rounded-pill bg-panel-success"
        />
        <time dateTime={updatedAt}>{updated}</time>
      </p>
    );
  }
  const failing = live === "reconnecting";
  return (
    <p
      title={updated}
      data-live={live}
      className={`flex shrink-0 items-center gap-2 text-xs ${failing ? "font-semibold text-panel-ink" : "text-panel-muted"}`}
    >
      <span
        key={updatedAt}
        aria-hidden
        className={`size-2 rounded-pill ${failing ? "bg-panel-warning" : "animate-panel-ping bg-panel-success"}`}
      />
      <span role="status">{words[live]}</span>
      <time dateTime={updatedAt} className="sr-only">
        {updated}
      </time>
    </p>
  );
}
