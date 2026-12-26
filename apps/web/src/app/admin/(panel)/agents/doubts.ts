import { useCallback, useSyncExternalStore } from "react";

import type { Permission } from "../permissions";

/**
 * A change of a permission that got no answer (#726), or an error of the server's own (a 5xx, #953).
 * It may have been made, so the row says so until it is known. Not by when a list is drawn: one that
 * was asked for before the change can come after it. Each list hands back the mark that its request
 * carried, and only one that was asked for after the change ended knows what came of it.
 */
export type Doubt = {
  permission: Permission;
  asked: boolean;
  /** The mark of this browser's requests from then on (`mark.ts`). */
  since: number;
  /** Closed since: while the row is open, what a switch says stays under it. */
  closed: boolean;
};

const NONE: readonly Doubt[] = [];
/**
 * By agent, for as long as the page's script lives and not only its row: Back brings a row again
 * with the list it had. The server never writes here.
 */
const kept = new Map<string, readonly Doubt[]>();
const rows = new Set<() => void>();
const listen = (row: () => void) => {
  rows.add(row);
  return () => void rows.delete(row);
};

export function keepDoubts(id: string, next: (before: readonly Doubt[]) => readonly Doubt[]): void {
  kept.set(id, next(kept.get(id) ?? NONE));
  rows.forEach((row) => row());
}

export function useDoubts(id: string): readonly Doubt[] {
  return useSyncExternalStore(
    listen,
    useCallback(() => kept.get(id) ?? NONE, [id]),
    () => NONE,
  );
}
