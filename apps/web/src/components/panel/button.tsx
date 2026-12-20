import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/**
 * The box of a panel button, without its colors: 48 px tall where the pointer may be a finger,
 * 40 px from 1024 px, with a control's radius and an edge (a loading view draws the same box).
 */
export const BUTTON_BOX =
  "inline-flex min-h-12 items-center justify-center gap-2 rounded-sm border px-4 text-sm font-semibold whitespace-nowrap lg:min-h-10";

/**
 * A panel button, for a `<button>` or for a link that reads as one.
 * - `primary`: the one action a screen is for (the accent as a fill, ink on it).
 * - `secondary`: every other action.
 */
export const buttonClass = cva(
  `${BUTTON_BOX} transition-colors outline-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink disabled:pointer-events-none`,
  {
    variants: {
      variant: {
        primary:
          "border-panel-brand bg-panel-brand text-panel-ink hover:border-panel-brand-ink hover:bg-panel-brand-ink hover:text-panel-raised",
        secondary: "border-panel-control bg-panel-raised text-panel-ink hover:bg-panel-sunken",
      },
    },
    defaultVariants: { variant: "secondary" },
  },
);

export type ButtonProps = ComponentProps<"button"> & VariantProps<typeof buttonClass>;

export function Button({ className, variant, ...props }: ButtonProps) {
  return <button className={cn(buttonClass({ variant }), className)} {...props} />;
}
