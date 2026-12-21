import { KEY_FACTS, ROW, SURFACE } from "@/components/panel/detail";
import { cn } from "@/lib/utils";

// The boxes the pro's page and its loading view share (docs/design/panel.md, "A record's page"),
// on top of the kit's frame (`components/panel/detail.tsx`).

/**
 * The four key facts, two by two until 1280 px. A date takes two lines in a column under about
 * 190 px, so four share a row only where each column is wider than that; under 640 px (two
 * columns of 150 px) the loading view gives the date its second line.
 */
export const FACTS_BOX = cn(SURFACE, KEY_FACTS, "sm:grid-cols-2 lg:grid-cols-2 xl:grid-cols-4");

/**
 * From 1280 px two columns: on the left what the decision reads (the documents, then the pro's
 * own words and photo), on the right the decision over the service areas. Under that, one column
 * in the order of the work: the documents, the words and photo, the decision, the areas.
 */
export const WORK = "flex min-w-0 flex-col gap-6";
export const SIDE = "flex min-w-0 flex-col gap-6";

/** The documents: one surface, one row per document. */
export const DOCUMENTS = SURFACE;
/** Rows 16 px apart, so a file link's 14 px reach never lies over the buttons under it. */
export const DOCUMENT = cn(ROW, "flex flex-col gap-4 py-4");
/** A document's name and its status, on one line while they fit. */
export const DOCUMENT_HEAD = "flex flex-wrap items-center justify-between gap-2";
/** A current document's heading: it takes the focus after a decision on it (#463). */
export const DOCUMENT_TITLE =
  "font-semibold break-words text-panel-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink";

/**
 * A link that opens a file in a new tab, through the panel's authorized route. Its reach is
 * 48 px tall where the pointer may be a finger (20 px of text, 14 px above and below).
 */
export const FILE_LINK =
  "relative inline-flex items-center gap-1 self-start text-sm font-semibold text-panel-ink underline after:absolute after:-inset-x-2 after:-inset-y-3.5 hover:no-underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink lg:after:hidden";

/**
 * The pro's service areas: a ZIP and its city each, side by side and wrapping. Laid on a `PANEL`,
 * whose column it turns into wrapping rows (a pro may serve 50 ZIPs).
 */
export const AREAS = "flex-row flex-wrap gap-1.5";
