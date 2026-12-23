"use client";

import { useEffect, useSyncExternalStore } from "react";

/**
 * What a page tells the top bar: the record it shows, and when its data was read. `updatedAt`
 * is the server's time of the reading; `receivedAt` is the reader's own clock when it arrived,
 * which is what "2 minutes ago" is counted from (the two clocks need not agree).
 */
export type ShellSlots = {
  crumb: string | null;
  updatedAt: string | null;
  receivedAt: number | null;
};

const EMPTY: ShellSlots = { crumb: null, updatedAt: null, receivedAt: null };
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
 * not just now: the data of a page the browser brought back from its history.
 */
export function PanelUpdated({ at, receivedAt }: { at: string; receivedAt?: number }) {
  useEffect(() => {
    set({ updatedAt: at, receivedAt: receivedAt ?? Date.now() });
    return () => set({ updatedAt: null, receivedAt: null });
  }, [at, receivedAt]);
  return null;
}
