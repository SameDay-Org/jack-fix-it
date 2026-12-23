"use client";

import { useEffect, useSyncExternalStore } from "react";

import type { SectionId } from "./nav";
import { NavBadge } from "./nav-badge";

/** What waits in a section, and the sentence a screen reader hears for it ("3 tickets open"). */
export type NavCount = { count: number; label: string };
export type NavCounts = Readonly<Partial<Record<SectionId, NavCount>>>;

const NONE: NavCounts = {};
const listeners = new Set<() => void>();
let counts = NONE;

function same(one: NavCounts, other: NavCounts): boolean {
  const sections = new Set([...Object.keys(one), ...Object.keys(other)] as SectionId[]);
  return [...sections].every(
    (section) =>
      one[section]?.count === other[section]?.count &&
      one[section]?.label === other[section]?.label,
  );
}

/** Tells the badges only when a figure or its sentence changed: most reads change neither. */
function set(next: NavCounts): void {
  if (same(counts, next)) return;
  counts = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * Rendered by a page that knows what waits in the panel's sections while it is open (the home
 * board, #778): the sidebar's badges show its counts, and lose them when the page goes. The
 * counts are the page's own, from the reads it already makes: nothing here reads anything, so
 * the page's reader stays the only one (#790, Vault N4).
 */
export function PanelCounts({ counts: given }: { counts: NavCounts }) {
  useEffect(() => set(given), [given]);
  useEffect(() => () => set(NONE), []);
  return null;
}

/**
 * A section's badge in the sidebar, from the open page's counts: nothing on the server, and
 * nothing while no page gives the section a count.
 */
export function LiveNavBadge({ section, locale }: { section: SectionId; locale: string }) {
  const one = useSyncExternalStore(
    subscribe,
    () => counts,
    () => NONE,
  )[section];
  return one ? <NavBadge count={one.count} label={one.label} locale={locale} /> : null;
}
