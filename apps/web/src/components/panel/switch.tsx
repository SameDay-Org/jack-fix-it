import type { ComponentProps, ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * Something that is on or off from the press: its name, its state in words (never by color alone)
 * and the track. What it means goes under it, as its `aria-describedby`.
 */
export function Switch({
  checked,
  label,
  state,
  className,
  ...props
}: Omit<ComponentProps<"button">, "type" | "role" | "children"> & {
  checked: boolean;
  label: string;
  /** The state in words, for the eye: a screen reader has it from the switch itself. */
  state: ReactNode;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className={cn(
        "flex min-h-12 w-full items-center justify-between gap-3 rounded-sm text-left text-sm font-semibold text-panel-ink outline-none focus-visible:ring-2 focus-visible:ring-panel-brand-ink lg:min-h-10",
        className,
      )}
      {...props}
    >
      <span className="min-w-0 break-words">{label}</span>
      <span aria-hidden className="flex shrink-0 items-center gap-2">
        <span className="text-xs text-panel-muted">{state}</span>
        <span
          className={cn(
            "relative h-6 w-10 rounded-pill ring-1 transition-colors duration-150 ease-panel ring-inset",
            checked
              ? "bg-panel-brand-ink ring-panel-brand-ink"
              : "bg-panel-sunken ring-panel-control",
          )}
        >
          <span
            className={cn(
              "absolute top-1 left-1 size-4 rounded-pill bg-panel-raised ring-1 ring-panel-control transition-[translate] duration-150 ease-panel",
              checked && "translate-x-4",
            )}
          />
        </span>
      </span>
    </button>
  );
}
