/*
 * The board's frame, shared by the page and its loading view so nothing moves when the data
 * arrives: the reader's three numbers, then the cards, one column on a phone,
 * two from 768 px and three from 1280 px. A card's rows are only known when they arrive: its
 * head holds its place, its height follows its rows.
 */

/**
 * The reader's three numbers: one under the other on a phone, where a third of the width cannot
 * hold a long word of their labels ("SEGUIMIENTOS"), a row of three from 640 px.
 */
export const NUMBERS = "grid gap-2 sm:grid-cols-3 sm:gap-4";

/** One of them: on a phone, a line with its label on the left and its value on the right. */
export const STAT =
  "flex-row items-center justify-between gap-3 p-3 sm:flex-col sm:items-stretch sm:justify-start sm:gap-1 sm:p-4";

/**
 * The cards, each as tall as what it holds (an empty one is its head). Their box takes no part
 * in the browser's scroll anchoring: a card that changes place is moved, not drawn again, so
 * the browser took the card the reader was on as its anchor and scrolled the page after it, by
 * a row of cards or to the top (measured in Edge: scrollY 420 -> 25 at 1280 px, 1300 -> 0 at
 * 390 px). The page stays where the reader left it.
 */
export const CARDS = "grid items-start gap-4 [overflow-anchor:none] md:grid-cols-2 xl:grid-cols-3";

/** One card: a raised surface, its head, then its rows. */
export const CARD =
  "flex min-w-0 flex-col overflow-hidden rounded-md border border-panel-line bg-panel-raised";

/** The card's name and "See all", its count, and the line about its oldest row. */
export const CARD_HEAD = "flex flex-col gap-1 p-4";

/** The card's name beside "See all", on one line while both fit. */
export const CARD_TITLE_ROW = "flex items-baseline justify-between gap-3";

/** The count and what it counts ("7 requests waiting"). */
export const CARD_COUNT = "flex flex-wrap items-baseline gap-x-2";

/**
 * The line under the count: how long the oldest row has waited, or, on an empty card, its one
 * quiet sentence; so every card's head is as tall as the loading view's.
 */
export const CARD_LINE = "text-xs text-panel-muted";

/**
 * The same line when the card's oldest row is past its target: in ink, behind the row marker's
 * own sign, on one line of the same height.
 */
export const CARD_LINE_OVERDUE = "flex items-center gap-1 text-xs font-semibold text-panel-ink";

/**
 * "See all": its reach is 48 px tall where the pointer may be a finger (as the back link's), a
 * plain text link from 1024 px.
 */
export const SEE_ALL =
  "relative shrink-0 text-sm font-semibold whitespace-nowrap text-panel-ink after:absolute after:-inset-x-2 after:-inset-y-3.5 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink lg:after:hidden";
