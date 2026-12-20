import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * The top of a panel page: its one `h1`, an optional sentence under it, and the page's own
 * actions on the right (under the title when they do not fit).
 */
export function PageHeader({
  title,
  description,
  actions,
  className,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-wrap items-start justify-between gap-x-6 gap-y-3", className)}>
      <div className="flex min-w-0 flex-col gap-1">
        <h1 className="text-xl font-bold tracking-tight text-balance break-words text-panel-ink">
          {title}
        </h1>
        {description ? <p className="max-w-prose text-sm text-panel-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}
