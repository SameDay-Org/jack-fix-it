// The boxes the pros list and its loading view share, beside the work list's own (the kit's
// work-list): placement only, each side adds its own colors.

/**
 * A pro's facts after their name and categories, in the order the team reads them: their
 * documents (what waits for a decision), their ZIPs, since when they wait. Columns of a fixed
 * width from 1024 px, so they line up from row to row and under the header; a wrapping line of
 * labelled facts on a phone.
 */
export const FACTS =
  "flex flex-wrap items-center gap-x-4 gap-y-2 lg:grid lg:w-[28rem] lg:grid-cols-[minmax(0,1fr)_4.5rem_10rem] lg:gap-3 xl:w-144 xl:grid-cols-[minmax(0,1fr)_--spacing(20)_--spacing(48)] xl:gap-4";
/** A count's column: its figures line up on the right. */
export const FACT_COUNT = "lg:text-right";
