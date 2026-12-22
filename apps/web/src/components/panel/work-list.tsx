import Link from "next/link";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

import { Count } from "./count";

// A work list (docs/design/panel.md, "A work list"): its tabs as chips, a bar that stays under
// the top bar, one raised table from 1024 px and a card per row under it. These are the boxes
// every list and its loading view share, so the frame the staff see while the API answers is
// the page's own; each list sets its own facts' columns and adds its own colors.

/** A tab: a chip 40 px tall, with an edge. */
export const TAB =
  "inline-flex h-10 items-center gap-2 rounded-pill border px-3.5 text-sm font-semibold";
/** It reaches 48 px where the pointer may be a finger. */
export const TAB_REACH = "relative after:absolute after:inset-x-0 after:-inset-y-1 lg:after:hidden";
export const TABS = "flex flex-wrap gap-2";
const TAB_FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink";
const TAB_OPEN = "border-panel-ink bg-panel-ink text-panel-raised";
const TAB_CLOSED = "border-panel-line bg-panel-raised text-panel-ink hover:bg-panel-sunken";

/** The bar and what it filters, as one block: the bar's own padding is its gap. */
export const WORK = "-mt-3 flex flex-col";

/**
 * The bar of a list's filters. It stays under the top bar (56 px) while the list scrolls, over
 * the whole width of the page so no row shows beside it, as long as it leaves the list most of
 * the screen (`STICK_SHARE`). Taller than that (the queue's fields open on a short screen, long
 * tabs wrapping, or zoomed in), it is an ordinary block that scrolls away with the page
 * (`data-sticks="false"`), so it never covers the row that has the focus (WCAG 2.4.11). Drawn by
 * `WorkBar`, which measures it and says its height to the block it heads for the rows.
 */
export const BAR =
  "sticky top-[3.5rem] z-10 -mx-4 bg-panel-canvas px-4 py-3 max-lg:max-h-[calc(100dvh-3.5rem)] max-lg:overflow-y-auto md:-mx-8 md:px-8 min-[90rem]:-mx-12 min-[90rem]:px-12 min-[120rem]:-mx-16 min-[120rem]:px-16 data-[sticks=false]:static data-[sticks=false]:max-h-none data-[sticks=false]:overflow-visible";

/**
 * The share of the screen's height the bar may take and still stay put: the list keeps at
 * least the rest, less the top bar, to show the row that has the focus.
 */
export const STICK_SHARE = 0.4;

/**
 * The bar's height as it is drawn, open or closed, on the block that holds the bar and the
 * list (`WORK`): set by the bar itself (`WorkBar`), read by the rows (`ROWS`). Zero while the
 * bar scrolls away with the page: then it covers nothing.
 */
export const BAR_HEIGHT = "--work-bar";

/** The list: one raised table from 1024 px, a card per row under it. */
export const LIST =
  "lg:overflow-hidden lg:rounded-md lg:border lg:border-panel-line lg:bg-panel-raised";
export const HEAD =
  "hidden items-center gap-4 border-b border-panel-line bg-panel-sunken px-4 py-2 text-xs font-semibold tracking-wide uppercase lg:flex";
/**
 * A row's link that takes the focus is scrolled clear of the filters' bar, at the height the
 * bar has now (the queue's fields open on a phone make it 370 px, closed it is 72), and of what
 * is above the link in its row (its padding, and from 1024 px the centering of a title beside
 * taller facts: up to 34 px, measured in Spanish): going up the list with Shift+Tab never lands
 * a row under the bar. The page's own scroll padding keeps it clear of the top bar (`layout.tsx`). Until the
 * bar has measured itself, the closed bar's height stands in.
 */
export const ROWS =
  "flex flex-col gap-2 lg:gap-0 [&_a]:scroll-mt-[calc(var(--work-bar,--spacing(21))+--spacing(9))]";
/** One row of the table, or its card (`ListRow` gives the row; this, the card). */
export const ROW =
  "max-lg:flex-col max-lg:items-stretch max-lg:gap-2 max-lg:rounded-md max-lg:border max-lg:bg-panel-raised max-lg:last:border-b lg:gap-4";
/** The status fact takes a line of its own on a phone. */
export const FACT_STATUS = "flex flex-wrap items-center gap-1.5 max-lg:w-full";
export const FACT = "flex max-w-full min-w-0 items-baseline gap-1.5 text-sm lg:block";
/** The links under the list: back to the start, more rows. */
export const PAGING = "flex flex-wrap gap-3 pt-4";

export type ListTab = {
  key: string;
  href: string;
  label: string;
  /** How many rows the tab holds, zero included; none when it is not known. */
  count?: number | null;
};

/**
 * A list's tabs: chips, the open one filled with ink and marked `aria-current`, each with its
 * count as a plain tabular figure that runs to a new value.
 */
export function ListTabs({
  label,
  tabs,
  current,
  locale,
  className,
}: {
  label: string;
  tabs: ListTab[];
  current: string;
  locale: string;
  className?: string;
}) {
  return (
    <nav data-part="tabs" aria-label={label} className={cn(TABS, className)}>
      {tabs.map((tab) => (
        <Link
          key={tab.key}
          href={tab.href}
          aria-current={tab.key === current ? "true" : undefined}
          className={cn(
            TAB,
            TAB_REACH,
            TAB_FOCUS,
            "group/tab",
            tab.key === current ? TAB_OPEN : TAB_CLOSED,
          )}
        >
          {tab.label}
          {tab.count === undefined || tab.count === null ? null : (
            <Count
              value={tab.count}
              locale={locale}
              className="font-normal text-panel-muted group-aria-[current=true]/tab:text-panel-raised"
            />
          )}
        </Link>
      ))}
    </nav>
  );
}

/**
 * One fact of a row: its name beside it on a phone, where the table's header is not drawn, and
 * for a screen reader only from 1024 px, where the header names the column.
 */
export function ListFact({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn(FACT, className)}>
      <span className="shrink-0 text-xs text-panel-muted lg:sr-only">{label}</span>
      {children}
    </div>
  );
}
