import { Inbox, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * A list or a page with nothing to show: what is missing, one sentence on why or what comes
 * next, and at most one action. Set left like the rest of the panel, with a plain icon.
 */
export function EmptyState({
  icon: Icon = Inbox,
  title,
  children,
  action,
  className,
}: {
  icon?: LucideIcon;
  title: string;
  /** One sentence. */
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex items-start gap-3 rounded-md border border-panel-line bg-panel-raised p-6",
        className,
      )}
    >
      <Icon aria-hidden className="size-5 shrink-0 text-panel-muted" />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="text-sm font-semibold break-words text-panel-ink">{title}</p>
        {children ? <p className="max-w-prose text-sm text-panel-muted">{children}</p> : null}
        {action ? <div className="mt-2 flex">{action}</div> : null}
      </div>
    </div>
  );
}
