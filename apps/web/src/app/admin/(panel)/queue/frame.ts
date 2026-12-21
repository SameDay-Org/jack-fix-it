// The boxes the queue and its loading view share, so the frame the staff see while the API
// answers is the page's own (docs/design/panel.md, "A loading view is its page's frame").
// Placement only: each side adds its own colors.

// The work list's boxes every list shares (tabs, the bar, the table, a row's card) are the kit's.
export {
  BAR,
  FACT,
  FACT_STATUS,
  HEAD,
  LIST,
  PAGING,
  ROW,
  ROWS,
  TAB,
  TAB_REACH,
  WORK,
} from "@/components/panel/work-list";

/** The bar on a phone: one button that opens the fields. */
export const BAR_PHONE = "flex min-h-12 items-center gap-3 lg:hidden";

/** The fields: two columns on a phone, one line from 1024 px. */
export const FIELDS = "grid grid-cols-2 gap-3 lg:flex lg:items-end";
export const FIELD_WIDE = "col-span-2 flex flex-col gap-1 lg:min-w-0 lg:flex-1";
export const FIELD = "flex flex-col gap-1 lg:min-w-0 lg:flex-1";
export const FIELD_ZIP = "flex flex-col gap-1 lg:w-24 lg:flex-none";
export const FIELD_ACTIONS = "col-span-2 flex flex-wrap items-center gap-2 lg:flex-none";
export const FIELD_LABEL = "text-xs font-semibold";

/**
 * A request's facts after its name, in the order the team reads them: status, first contact,
 * age, who holds it. Columns of a fixed width from 1024 px, so they line up from row to row
 * and under the header (the age's column is as wide as its name in Spanish, the longer one);
 * a wrapping line of labelled facts on a phone.
 */
export const FACTS =
  "flex flex-wrap items-center gap-x-4 gap-y-2 lg:grid lg:w-[32rem] lg:grid-cols-[minmax(0,1.2fr)_8.5rem_5.5rem_minmax(0,1fr)] lg:gap-3 xl:w-168 xl:grid-cols-[minmax(0,1.6fr)_--spacing(36)_--spacing(22)_minmax(0,1fr)] xl:gap-4";
export const FACT_AGE = "lg:text-right";
