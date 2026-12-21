import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/**
 * The box of a field: a control's radius and edge on a raised surface. The type is 16 px under
 * 1024 px, so a phone does not zoom in on focus, and 14 px from there.
 */
export const FIELD =
  "w-full rounded-sm border border-panel-control bg-panel-raised px-3 text-base text-panel-ink outline-none placeholder:text-panel-muted focus-visible:border-panel-brand-ink focus-visible:ring-2 focus-visible:ring-panel-brand-ink lg:text-sm";

/** One line tall: 48 px where the pointer may be a finger, 40 px from 1024 px. */
const LINE = "h-12 lg:h-10";

export function Label({ className, ...props }: ComponentProps<"label">) {
  return <label className={cn("text-sm font-semibold text-panel-ink", className)} {...props} />;
}

export function Input({ className, ...props }: ComponentProps<"input">) {
  return <input className={cn(FIELD, LINE, className)} {...props} />;
}

export function Select({ className, ...props }: ComponentProps<"select">) {
  return <select className={cn(FIELD, LINE, className)} {...props} />;
}

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  return <textarea className={cn(FIELD, "py-2", className)} {...props} />;
}
