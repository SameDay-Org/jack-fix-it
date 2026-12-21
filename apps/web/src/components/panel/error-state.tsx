import { CircleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * What could not be read, said once and calmly where the data would be: one sentence, at most
 * one way on (a retry, the way back). The box of an `EmptyState`, announced as an alert; the
 * icon carries the state and the words stay ink.
 */
export function ErrorState({
  title,
  action,
  className,
}: {
  /** One sentence. */
  title: string;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        "flex items-start gap-3 rounded-md border border-panel-line bg-panel-raised p-6",
        className,
      )}
    >
      <CircleAlert aria-hidden className="size-5 shrink-0 text-panel-danger" />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="text-sm font-semibold break-words text-panel-ink">{title}</p>
        {action ? <div className="mt-2 flex">{action}</div> : null}
      </div>
    </div>
  );
}
