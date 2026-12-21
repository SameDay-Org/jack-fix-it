import { ROW, SURFACE } from "@/components/panel/detail";
import { cn } from "@/lib/utils";

// The boxes the pro's page and its loading view share (docs/design/panel.md, "A record's page"),
// on top of the kit's frame (`components/panel/detail.tsx`).

/**
 * From 1280 px two columns: the documents on the left, and on the right the decision (which
 * reads them) over the profile. Under that, one column in the order of the work: the documents,
 * then the decision, then the profile.
 */
export const WORK = "flex min-w-0 flex-col gap-6";
export const SIDE = "flex min-w-0 flex-col gap-6";

/** The documents: one surface, one row per document. */
export const DOCUMENTS = SURFACE;
export const DOCUMENT = cn(ROW, "flex flex-col gap-3 py-4");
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
