// The boxes the disputes list and its loading view share, beside the work list's own (the
// kit's work-list): placement only, each side adds its own colors.

/**
 * A dispute's facts after its code, its two people and its reason, in the order the team reads
 * them: where it stands, how long it has waited, the money at stake. Columns of a fixed width
 * from 1024 px, so they line up from row to row and under the header; a wrapping line of
 * labelled facts on a phone. The widths hold the longest words measured in Edge: the status's
 * badge ("Pagado al profesional", 138 px, in a column of 144), the wait, which never wraps
 * ("Abierta hace 47 h · espera larga", 192 px, in 200), and the two amounts, on one line from
 * 1280 px (Spanish ones with four figures, 198 px, in 200) and on two under that.
 */
export const FACTS =
  "flex flex-wrap items-center gap-x-4 gap-y-2 lg:grid lg:w-[32rem] lg:grid-cols-[minmax(0,1fr)_12.5rem_9rem] lg:gap-3 xl:w-144 xl:grid-cols-[minmax(0,1fr)_--spacing(50)_--spacing(50)] xl:gap-4";
/** The money's column: its figures line up on the right. */
export const FACT_MONEY = "lg:text-right";
