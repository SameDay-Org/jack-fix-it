import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

export type BadgeTone = "neutral" | "info" | "success" | "warning" | "danger" | "urgent";

/** The box of every badge: a pill one caption tall, whose words never break mid-row. */
export const BADGE =
  "inline-flex min-h-6 items-center gap-1 rounded-pill px-2.5 py-0.5 text-xs font-semibold";

/**
 * How a badge reads. The color is never the only signal: the words say the state, and the
 * tints carry ink (docs/design/panel.md, "Pairs we do not use").
 * - `neutral`: a fact with no call to act (a closed request, the bucket a request sits in).
 * - `info`: under way, nothing asked of the reader.
 * - `success`: done well.
 * - `warning`: waits on the team (an amber fill, ink on it).
 * - `danger`: late or failed (a red fill, the one place white sits on a state).
 * - `urgent`: flagged for speed (a red tint; give it an icon in `text-panel-danger`).
 */
export const BADGE_TONE: Record<BadgeTone, string> = {
  neutral: "border border-panel-line bg-panel-raised text-panel-ink",
  info: "bg-panel-info-soft text-panel-info",
  success: "bg-panel-success-soft text-panel-ink",
  warning: "bg-panel-warning text-panel-ink",
  danger: "bg-panel-danger text-panel-raised",
  urgent: "bg-panel-danger-soft text-panel-ink",
};

/** What a record is, in two or three words: a status, a flag, a bucket. */
export function Badge({
  tone = "neutral",
  className,
  ...props
}: ComponentProps<"span"> & { tone?: BadgeTone }) {
  return <span className={cn(BADGE, BADGE_TONE[tone], className)} {...props} />;
}
