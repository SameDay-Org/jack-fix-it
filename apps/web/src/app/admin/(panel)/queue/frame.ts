// The boxes the queue and its loading view share, so the frame the staff see while the API
// answers is the page's own (docs/design/panel.md, "A loading view is its page's frame").
// Placement only: each side adds its own colors.

/** A bucket's tab: a chip 40 px tall, with an edge. */
export const TAB =
  "inline-flex h-10 items-center gap-2 rounded-pill border px-3.5 text-sm font-semibold";
/** It reaches 48 px where the pointer may be a finger. */
export const TAB_REACH = "relative after:absolute after:inset-x-0 after:-inset-y-1 lg:after:hidden";

/** The filters and what they filter, as one block: the bar's own padding is its gap. */
export const WORK = "-mt-3 flex flex-col";

/**
 * The filters' bar. It stays under the top bar (56 px) while the list scrolls, over the whole
 * width of the page so no row shows beside it, as long as it leaves the list most of the screen
 * (`STICK_SHARE`). Taller than that (the fields open on a short screen, or zoomed in), it is an
 * ordinary block that scrolls away with the page (`data-sticks="false"`, set by `FilterBar`),
 * so it never covers the row that has the focus (WCAG 2.4.11). It says its own height to the
 * block it heads (`BAR_HEIGHT`), which the rows read.
 */
export const BAR =
  "sticky top-14 z-10 -mx-4 bg-panel-canvas px-4 py-3 max-lg:max-h-[calc(100dvh-3.5rem)] max-lg:overflow-y-auto md:-mx-8 md:px-8 data-[sticks=false]:static data-[sticks=false]:max-h-none data-[sticks=false]:overflow-visible";

/**
 * The share of the screen's height the bar may take and still stay put: the list keeps at
 * least the rest, less the top bar, to show the row that has the focus.
 */
export const STICK_SHARE = 0.4;

/**
 * The bar's height as it is drawn, open or closed, on the block that holds the bar and the
 * list (`WORK`): set by the bar itself (`FilterBar`), read by the rows (`ROWS`). Zero while the
 * bar scrolls away with the page: then it covers nothing.
 */
export const BAR_HEIGHT = "--work-bar";

/** The bar on a phone: one button that opens the fields. */
export const BAR_PHONE = "flex min-h-12 items-center gap-3 lg:hidden";

/** The fields: two columns on a phone, one line from 1024 px. */
export const FIELDS = "grid grid-cols-2 gap-3 lg:flex lg:items-end";
export const FIELD_WIDE = "col-span-2 flex flex-col gap-1 lg:min-w-0 lg:flex-1";
export const FIELD = "flex flex-col gap-1 lg:min-w-0 lg:flex-1";
export const FIELD_ZIP = "flex flex-col gap-1 lg:w-24 lg:flex-none";
export const FIELD_ACTIONS = "col-span-2 flex flex-wrap items-center gap-2 lg:flex-none";
export const FIELD_LABEL = "text-xs font-semibold";

/** The list: one raised table from 1024 px, a card per request under it. */
export const LIST =
  "lg:overflow-hidden lg:rounded-md lg:border lg:border-panel-line lg:bg-panel-raised";
export const HEAD =
  "hidden items-center gap-4 border-b border-panel-line bg-panel-sunken px-4 py-2 text-xs font-semibold tracking-wide uppercase lg:flex";
/**
 * A row's link that takes the focus is scrolled clear of the filters' bar, at the height the
 * bar has now (the fields open on a phone make it 370 px, closed it is 72), and of what is
 * above the link in its row (its padding, and from 1024 px the centering of a title beside
 * taller facts: up to 34 px, measured in Spanish): going up the list with Shift+Tab never
 * lands a row under the bar.
 * The page's own scroll padding keeps it clear of the top bar (`layout.tsx`). Until the bar
 * has measured itself, the closed bar's height stands in.
 */
export const ROWS =
  "flex flex-col gap-2 lg:gap-0 [&_a]:scroll-mt-[calc(var(--work-bar,5.25rem)+2.25rem)]";
/** One request: a row of the table, or its card (`ListRow` gives the row; this, the card). */
export const ROW =
  "max-lg:flex-col max-lg:items-stretch max-lg:gap-2 max-lg:rounded-md max-lg:border max-lg:bg-panel-raised max-lg:last:border-b lg:gap-4";
/**
 * A request's facts after its name, in the order the team reads them: status, first contact,
 * age, who holds it. Columns of a fixed width from 1024 px, so they line up from row to row
 * and under the header (the age's column is as wide as its name in Spanish, the longer one);
 * a wrapping line of labelled facts on a phone.
 */
export const FACTS =
  "flex flex-wrap items-center gap-x-4 gap-y-2 lg:grid lg:w-[32rem] lg:grid-cols-[minmax(0,1.2fr)_8.5rem_5.5rem_minmax(0,1fr)] lg:gap-3 xl:w-[42rem] xl:grid-cols-[minmax(0,1.6fr)_9rem_5.5rem_minmax(0,1fr)] xl:gap-4";
export const FACT_STATUS = "flex flex-wrap items-center gap-1.5 max-lg:w-full";
export const FACT = "flex max-w-full min-w-0 items-baseline gap-1.5 text-sm lg:block";
export const FACT_AGE = "lg:text-right";
/** The links under the list: back to the start, more requests. */
export const PAGING = "flex flex-wrap gap-3 pt-4";
