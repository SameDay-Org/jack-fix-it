"use client";

import { usePathname, useSearchParams } from "next/navigation";
import { useEffect, useSyncExternalStore } from "react";

export type Phase = "idle" | "loading" | "done";

/** A page that arrives sooner than this shows no bar at all. */
export const PROGRESS_DELAY_MS = 120;
/** The finished bar's fade (the `duration-300` below). */
export const PROGRESS_FADE_MS = 300;
/** A navigation that never arrives (a download, a cancelled load) does not leave the bar on. */
export const PROGRESS_GIVE_UP_MS = 20_000;

const listeners = new Set<() => void>();
let phase: Phase = "idle";
let timers: ReturnType<typeof setTimeout>[] = [];

function set(next: Phase): void {
  phase = next;
  for (const listener of listeners) listener();
}

function later(run: () => void, ms: number): void {
  timers.push(setTimeout(run, ms));
}

function clearTimers(): void {
  for (const timer of timers) clearTimeout(timer);
  timers = [];
}

/** A navigation started: the bar shows if the page is not there within PROGRESS_DELAY_MS. */
export function beginNavigation(): void {
  clearTimers();
  if (phase === "done") set("idle");
  later(() => set("loading"), PROGRESS_DELAY_MS);
  later(endNavigation, PROGRESS_GIVE_UP_MS);
}

/**
 * The page arrived: a bar on screen completes and fades; one still waiting never shows. More
 * than one thing says so (the address changed, the navigation settled): the first ends the bar,
 * and the others leave its fade alone.
 */
export function endNavigation(): void {
  if (phase === "done") return;
  clearTimers();
  if (phase !== "loading") return;
  set("done");
  later(() => set("idle"), PROGRESS_FADE_MS);
}

export const progressPhase = (): Phase => phase;

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * Whether a click starts a navigation to another page of this site in this tab: a plain left
 * click on a link, not a new tab or a download, to an address other than the current one
 * (a change of `#fragment` alone loads nothing).
 */
export function startsNavigation(
  event: Pick<MouseEvent, "button" | "ctrlKey" | "metaKey" | "shiftKey" | "altKey" | "target">,
  current: Pick<Location, "origin" | "pathname" | "search">,
): boolean {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
    return false;
  }
  const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
  if (!(link instanceof HTMLAnchorElement) || link.hasAttribute("download")) return false;
  if (link.target && link.target !== "_self") return false;
  return (
    link.origin === current.origin &&
    (link.pathname !== current.pathname || link.search !== current.search)
  );
}

/**
 * The thin bar at the top of the window while a page is on its way. It never takes a click.
 * Under Reduce Motion it does not creep: it is a still line while the page loads.
 */
export function NavProgress() {
  const now = useSyncExternalStore(subscribe, progressPhase, () => "idle" as const);
  const pathname = usePathname();
  const search = useSearchParams().toString();

  useEffect(() => endNavigation(), [pathname, search]);

  useEffect(() => {
    const onClick = (event: MouseEvent): void => {
      if (startsNavigation(event, window.location)) beginNavigation();
    };
    // Capture: Next's own link handler stops the event's default before it bubbles here.
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, []);

  return (
    <div aria-hidden className="pointer-events-none fixed inset-x-0 top-0 z-50 h-0.5">
      <div
        data-progress={now}
        className="h-full origin-left bg-panel-brand opacity-0 data-[progress=done]:transition-opacity data-[progress=done]:duration-300 data-[progress=loading]:animate-panel-progress data-[progress=loading]:opacity-100"
      />
    </div>
  );
}
