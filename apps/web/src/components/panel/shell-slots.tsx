"use client";

import { useEffect, useSyncExternalStore } from "react";

/** How a page that keeps itself current is doing: its reads succeed, or the last one failed. */
export type LiveState = "live" | "reconnecting";

/**
 * What a page tells the top bar: the record it shows, and when its data was read. `updatedAt`
 * is the server's time of the reading; `receivedAt` is the reader's own clock when it arrived,
 * which is what "2 minutes ago" is counted from (the two clocks need not agree). `live` is set
 * by a page that keeps itself current in the browser, and says how that is going.
 */
export type ShellSlots = {
  crumb: string | null;
  updatedAt: string | null;
  receivedAt: number | null;
  live: LiveState | null;
};

const EMPTY: ShellSlots = { crumb: null, updatedAt: null, receivedAt: null, live: null };
const listeners = new Set<() => void>();
let slots = EMPTY;

function set(patch: Partial<ShellSlots>): void {
  slots = { ...slots, ...patch };
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The slots as the open page filled them; empty on the server and until a page fills one. */
export function useShellSlots(): ShellSlots {
  return useSyncExternalStore(
    subscribe,
    () => slots,
    () => EMPTY,
  );
}

/** Rendered by a record's page: names the record in the top bar, after its section. */
export function PanelCrumb({ label }: { label: string }) {
  useEffect(() => {
    set({ crumb: label });
    return () => set({ crumb: null });
  }, [label]);
  return null;
}

/**
 * Rendered by a page that reads its data again by itself: when it last did (ISO 8601).
 * `receivedAt` is when that reading reached this tab (the reader's clock, in ms) when that was
 * not just now: the data of a page the browser brought back from its history. `live` is for a
 * page that keeps itself current in the browser: whether its reads succeed ("live") or the last
 * one failed and what shows may be old ("reconnecting"); the bar then says so at every width.
 */
export function PanelUpdated({
  at,
  receivedAt,
  live,
}: {
  at: string;
  receivedAt?: number;
  live?: LiveState;
}) {
  useEffect(() => {
    set({ updatedAt: at, receivedAt: receivedAt ?? Date.now() });
    return () => set({ updatedAt: null, receivedAt: null });
  }, [at, receivedAt]);
  // Its own effect: a read that fails changes the state, not when the data was read.
  useEffect(() => {
    set({ live: live ?? null });
    return () => set({ live: null });
  }, [live]);
  return null;
}
