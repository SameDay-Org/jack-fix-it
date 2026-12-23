import { Minus, TrendingDown, TrendingUp, TriangleAlert, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

import { Count } from "./count";

export type StatTone = "neutral" | "positive" | "negative" | "warning";

/** The change's icon and color: the icon says the direction, so color is not the only signal. */
const DELTA: Record<StatTone, { icon: LucideIcon; className: string }> = {
  neutral: { icon: Minus, className: "text-panel-muted" },
  positive: { icon: TrendingUp, className: "text-panel-brand-ink" },
  negative: { icon: TrendingDown, className: "text-panel-danger" },
  // Amber is a fill, never text or an icon on a light surface (2.08:1).
  warning: { icon: TriangleAlert, className: "rounded-pill bg-panel-warning px-2 text-panel-ink" },
};

/**
 * One figure with its name: a count runs to its new value when it changes (a formatted value,
 * such as money or a duration, is shown as given). `delta` is the change, already worded and
 * formatted by the caller; `tone` says how to read it.
 */
export function Stat({
  label,
  value,
  locale,
  delta,
  tone = "neutral",
  className,
}: {
  label: string;
  /** A number runs as a `Count`; anything else (a dash with words for a screen reader) shows as is. */
  value: number | ReactNode;
  /** For the digits of a count. */
  locale: string;
  delta?: string;
  tone?: StatTone;
  className?: string;
}) {
  const { icon: Icon, className: deltaClass } = DELTA[tone];
  return (
    <div
      className={cn(
        "flex min-w-0 flex-col gap-1 rounded-md border border-panel-line bg-panel-raised p-4",
        className,
      )}
    >
      <p className="text-xs font-semibold tracking-wide break-words text-panel-muted uppercase">
        {label}
      </p>
      <p className="text-2xl font-bold break-words text-panel-ink tabular-nums">
        {typeof value === "number" ? <Count value={value} locale={locale} /> : value}
      </p>
      {delta ? (
        <p
          data-tone={tone}
          className={cn(
            "inline-flex items-center gap-1 self-start text-xs font-semibold",
            deltaClass,
          )}
        >
          <Icon aria-hidden className="size-4 shrink-0" />
          {delta}
        </p>
      ) : null}
    </div>
  );
}
