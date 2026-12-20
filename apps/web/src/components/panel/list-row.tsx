import Link from "next/link";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export type Density = "comfortable" | "compact";

/** A row's height: compact rows keep a 48 px touch target on a phone. */
export const ROW_DENSITY: Record<Density, string> = {
  comfortable: "min-h-16 py-3",
  compact: "min-h-12 py-2 lg:min-h-10",
};

/**
 * One record in a list (`<ul>` or `<ol>`): a title, a muted line under it, and optional slots
 * before and after. With `href` the whole row opens the record, as one link named by the title.
 */
export function ListRow({
  title,
  meta,
  href,
  leading,
  trailing,
  density = "comfortable",
  className,
}: {
  title: ReactNode;
  meta?: ReactNode;
  href?: string;
  leading?: ReactNode;
  trailing?: ReactNode;
  density?: Density;
  className?: string;
}) {
  return (
    <li
      data-density={density}
      className={cn(
        "relative flex items-center gap-3 border-b border-panel-line px-4 last:border-b-0",
        href && "hover:bg-panel-sunken",
        ROW_DENSITY[density],
        className,
      )}
    >
      {leading ? <div className="shrink-0">{leading}</div> : null}
      <div className="flex min-w-0 flex-1 flex-col">
        {href ? (
          <Link
            href={href}
            className="truncate text-sm font-semibold text-panel-ink outline-none after:absolute after:inset-0 focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-panel-brand-ink"
          >
            {title}
          </Link>
        ) : (
          <p className="truncate text-sm font-semibold text-panel-ink">{title}</p>
        )}
        {meta ? <p className="truncate text-xs text-panel-muted">{meta}</p> : null}
      </div>
      {trailing ? <div className="shrink-0">{trailing}</div> : null}
    </li>
  );
}
