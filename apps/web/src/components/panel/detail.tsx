import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

// A record's page (the request card, a pro, a dispute): the boxes the page and its loading view
// share (docs/design/panel.md, "A loading view is its page's frame" and "A record's page"), and
// the one way a part of the page is drawn: a heading, then its content on one raised surface.
// Nothing is boxed inside a box.

/**
 * The one width every panel page has, set once by the panel's layout around the page: centred in
 * the area beside the sidebar, as wide as that area up to 1680 px (a spacing step, so the cap
 * grows with the page on a wide screen: 1785 px from 1440 px, 1890 px from 1920 px), its margins
 * growing with the screen. Under 768 px and at 768 px the margins are the ones the panel always had (16 and 32 px).
 * `data-panel-page` on the same box makes everything in it one step bigger from 1440 px and again
 * from 1920 px (theme/panel.css, "Wide screens"). A page never sets its own width: a paragraph
 * that must stay readable keeps `max-w-prose` inside the page.
 */
export const PAGE_WIDTH =
  "mx-auto w-full max-w-420 px-4 md:px-8 min-[90rem]:px-12 min-[120rem]:px-16";

/** The page's column: the back link, the header, the key facts, then the columns. */
export const PAGE = "flex flex-col gap-6";
/** `PageHeader`'s own boxes, for the loading view that cannot name the record yet. */
export const HEADER = "flex flex-wrap items-start justify-between gap-x-6 gap-y-3";
export const HEADER_TEXT = "flex min-w-0 flex-col gap-1";
/** The badges under the title: the record's status and its flags. */
export const BADGES = "flex flex-wrap items-center gap-2";
/**
 * From 1280 px the work is on the left (the actions, then the record's parts) and what is read
 * beside it stays on the right; under that, one column in the same order as the markup.
 */
export const COLUMNS =
  "flex flex-col gap-6 xl:grid xl:grid-cols-[minmax(0,1fr)_--spacing(80)] xl:items-start";
export const ACTIONS = "xl:col-start-1 xl:row-start-1";
export const ASIDE = "flex flex-col gap-6 xl:col-start-2 xl:row-span-2 xl:row-start-1";
export const PARTS = "flex flex-col gap-6 xl:col-start-1 xl:row-start-2";

/** The one raised surface a part's content sits on. */
export const SURFACE = "rounded-md border border-panel-line bg-panel-raised";
/** A surface with its own padding, for content that is not a list. */
export const PANEL = cn(SURFACE, "flex flex-col gap-4 p-4");
/** One row of a list drawn on a surface: a note, a follow-up, a quote, a document. */
export const ROW = "border-b border-panel-line px-4 py-3 last:border-b-0";

/**
 * A part's label and value pairs. The label column fits its text up to 40% of the surface,
 * then wraps (#593): an `auto` column let a long intake question take the whole row at 390 px,
 * which squeezed its answer to one letter per line and scrolled the page sideways.
 */
export const FACTS = "grid grid-cols-[fit-content(40%)_minmax(0,1fr)] gap-x-6 gap-y-3 text-sm";
export const TERM = "text-panel-muted";
/** The key facts under the header: a name over its value, as many across as fit. */
export const KEY_FACTS = "grid grid-cols-2 gap-x-6 gap-y-4 p-4 sm:grid-cols-3 lg:grid-cols-4";
export const KEY_FACT = "flex min-w-0 flex-col gap-1";
export const KEY_TERM = "text-xs text-panel-muted";
export const KEY_VALUE = "text-sm text-panel-ink";
/** A heading inside a part (the photos, the job's history). */
export const SUBHEAD = "text-xs font-semibold tracking-wide text-panel-muted uppercase";
/** A part's box: its heading and what is under it. */
export const SECTION = "flex flex-col gap-3";
export const SECTION_HEAD = "flex flex-col gap-1";
export const SECTION_TITLE = "text-base font-semibold text-panel-ink";

/** One part of the page: its heading (the part's name for a screen reader) and its content. */
export function Section({
  id,
  title,
  description,
  className,
  children,
}: {
  id: string;
  title: string;
  /** One sentence. */
  description?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={id} className={cn(SECTION, className)}>
      <div className={SECTION_HEAD}>
        <h2 id={id} className={SECTION_TITLE}>
          {title}
        </h2>
        {description ? <p className="text-sm text-panel-muted">{description}</p> : null}
      </div>
      {children}
    </section>
  );
}

const BACK =
  "relative inline-flex items-center gap-2 self-start text-sm font-semibold text-panel-ink after:absolute after:-inset-x-2 after:-inset-y-3.5 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink lg:after:hidden";

/** Back to the record's list; its reach is 48 px tall where the pointer may be a finger. */
export function BackLink({ href, label }: { href: string; label: string }) {
  return (
    <Link href={href} className={BACK}>
      <ArrowLeft aria-hidden className="size-4" />
      {label}
    </Link>
  );
}

/** One key fact: its name over its value, inside the facts' `<dl>` (`KEY_FACTS`). */
export function KeyFact({
  term,
  className,
  valueClassName,
  children,
}: {
  term: string;
  className?: string;
  valueClassName?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn(KEY_FACT, className)}>
      <dt className={KEY_TERM}>{term}</dt>
      <dd className={cn(KEY_VALUE, valueClassName)}>{children}</dd>
    </div>
  );
}

/** A part with nothing in it yet: one muted sentence, no box. */
export function Nothing({ children }: { children: ReactNode }) {
  return <p className="text-sm text-panel-muted">{children}</p>;
}
