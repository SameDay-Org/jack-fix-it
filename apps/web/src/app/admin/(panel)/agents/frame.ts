// The boxes the team's list and its loading view share, beside the work list's own (the kit's
// work-list): placement only, each side adds its own colors.

/** A person's place in the list: a line of the table from 1024 px, a card under that. */
export const PERSON =
  "border-b border-panel-line px-4 py-3 max-lg:rounded-md max-lg:border max-lg:bg-panel-raised lg:last:border-b-0";

/**
 * Who it is and their facts, in the order they are read: the role, whether the account is active,
 * what its password is; then the button. Columns from 1024 px, so they line up from row to row and
 * under the header, with room for an address on one line.
 */
export const LINE =
  "flex flex-wrap items-center gap-3 lg:grid lg:min-h-10 lg:grid-cols-[minmax(0,1fr)_--spacing(24)_--spacing(24)_--spacing(36)_--spacing(26)] xl:gap-x-4";
/** The name over the address: all of a card's first line but the button. */
export const WHO = "flex min-w-0 flex-1 flex-col";
/** The name, and the badge that says it is the viewer: one height with it and without. */
export const NAMED = "flex min-h-6 flex-wrap items-center gap-x-2 gap-y-1";
/** The facts: under both on a card, columns of the line above from 1024 px. */
export const FACTS =
  "flex flex-wrap items-center gap-x-4 gap-y-2 max-lg:order-last max-lg:basis-full lg:contents";
/** A badge among them on a card: no taller than the words, so every card is as tall as another. */
export const FACT_BADGE = "max-lg:-my-0.5";
/** The button, at the end of the line. */
export const MANAGE = "flex justify-end";
