import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * The top of a panel page: its one `h1`, an optional sentence under it, and the page's own
 * actions on the right (under the title when they do not fit). With `titleId` the `h1` can take
 * the focus: the heading an action on the page hands it to once its buttons are gone (#463).
 */
export function PageHeader({
  title,
  description,
  actions,
  titleId,
  className,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  titleId?: string;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-wrap items-start justify-between gap-x-6 gap-y-3", className)}>
      <div className="flex min-w-0 flex-col gap-1">
        <h1
          id={titleId}
          tabIndex={titleId ? -1 : undefined}
          className="text-xl font-bold tracking-tight text-balance break-words text-panel-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink"
        >
          {title}
        </h1>
        {description ? <p className="max-w-prose text-sm text-panel-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}
