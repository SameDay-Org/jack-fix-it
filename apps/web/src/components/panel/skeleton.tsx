import type { ComponentProps, ReactNode } from "react";

import { cn } from "@/lib/utils";

import { ROW_DENSITY, type Density } from "./list-row";

// A gray block with a sheen passing over it. Under Reduce Motion the sheen never starts (it
// rests outside the block), so the block is simply still.
const BLOCK =
  "relative block overflow-hidden bg-panel-skeleton after:absolute after:inset-0 after:-translate-x-full after:animate-panel-sheen after:bg-linear-to-r after:from-transparent after:via-panel-raised/70 after:to-transparent";

/** A line of text takes its line's full height, so the real text lands where the bar was. */
const LINE = {
  xs: "my-0.75 h-2.5", // text-xs, 12/16 (3 px above and below, and more with the page)
  sm: "my-1 h-3", // text-sm, 14/20
  base: "my-1.5 h-3", // text-base, 16/24
  lg: "my-1.5 h-4", // text-lg, 18/28
  xl: "my-1 h-5", // text-xl, 20/28
  "2xl": "my-1 h-6", // text-2xl, 24/32
  "3xl": "my-1.5 h-6", // text-3xl, 30/36
} as const;

/**
 * A placeholder block of any size (`className` gives it one). Hidden from screen readers. Its
 * corners are the smallest radius unless `className` names another: `cn` cannot drop ours for
 * a radius of the site's own (`rounded-pill`), and the stylesheet would then keep ours.
 */
export function Skeleton({ className, ...props }: ComponentProps<"span">) {
  const rounded = /(^|\s)rounded-/.test(className ?? "");
  return <span aria-hidden className={cn(BLOCK, !rounded && "rounded-xs", className)} {...props} />;
}

/** One line of text of the given type size; `className` sets its width. */
export function SkeletonLine({
  size = "sm",
  className,
}: {
  size?: keyof typeof LINE;
  className?: string;
}) {
  return <Skeleton data-skeleton="line" className={cn(LINE[size], "w-full", className)} />;
}

/**
 * The place of words the page will write, when the words are known before the data is: a
 * heading, a label, a sentence. They are in it, unseen, so the place is as wide as they are
 * and wraps where they will, in either language; a bar lies over them (one line of words
 * gives the same bar as `SkeletonLine`). `className` gives the words their type (`text-sm`,
 * `font-bold`), as on the page.
 */
export function SkeletonWords({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  return (
    <span
      aria-hidden
      data-skeleton="words"
      className={cn("relative block w-fit max-w-full", className)}
    >
      <span className="invisible">{children}</span>
      <Skeleton className="absolute inset-x-0 inset-y-[0.3em]" />
    </span>
  );
}

/**
 * The place of a control whose label is known before the data is: a tab, a filter, a button.
 * The whole box is the placeholder, with the label unseen in it, so it is as wide as the real
 * control and the row wraps as the real row will. `className` gives it the control's own box
 * (`inline-flex h-9 items-center rounded-pill px-4 text-sm font-semibold`).
 */
export function SkeletonControl({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  return (
    <Skeleton data-skeleton="control" className={cn("w-fit max-w-full", className)}>
      <span className="invisible">{children}</span>
    </Skeleton>
  );
}

/**
 * The box of a `Stat`: its label, its value and, with `delta`, the change under it. With
 * `label` (a label known before the data is) the label's place wraps as the `Stat`'s will.
 */
export function SkeletonStat({
  label,
  delta = false,
  className,
}: {
  label?: string;
  delta?: boolean;
  className?: string;
}) {
  return (
    <div
      aria-hidden
      data-skeleton="stat"
      className={cn(
        "flex flex-col gap-1 rounded-md border border-panel-line bg-panel-raised p-4",
        className,
      )}
    >
      {label ? (
        <SkeletonWords className="text-xs font-semibold tracking-wide break-words uppercase">
          {label}
        </SkeletonWords>
      ) : (
        <SkeletonLine size="xs" className="w-24" />
      )}
      <SkeletonLine size="2xl" className="w-16" />
      {delta ? <SkeletonLine size="xs" className="w-20" /> : null}
    </div>
  );
}

/** The box of a `ListRow` of the same density: a title and the muted line under it. */
export function SkeletonRow({
  density = "comfortable",
  className,
}: {
  density?: Density;
  className?: string;
}) {
  return (
    <li
      aria-hidden
      data-skeleton="row"
      className={cn(
        "flex items-center gap-3 border-b border-panel-line px-4 last:border-b-0",
        ROW_DENSITY[density],
        className,
      )}
    >
      <div className="flex min-w-0 flex-1 flex-col">
        <SkeletonLine className="w-2/5" />
        <SkeletonLine size="xs" className="w-3/5" />
      </div>
      <Skeleton className="h-6 w-16 rounded-pill" />
    </li>
  );
}

/** A table row of `columns` cells, for a `<tbody>`. */
export function SkeletonTableRow({
  columns,
  density = "comfortable",
}: {
  columns: number;
  density?: Density;
}) {
  return (
    <tr
      aria-hidden
      data-skeleton="table-row"
      className="border-b border-panel-line last:border-b-0"
    >
      {Array.from({ length: columns }, (_, index) => (
        <td key={index} className={cn("px-4", density === "compact" ? "py-2" : "py-3.5")}>
          <SkeletonLine className={index === 0 ? "w-3/4" : "w-1/2"} />
        </td>
      ))}
    </tr>
  );
}

/** A raised surface with a heading and `lines` lines of text; `className` sets its height. */
export function SkeletonCard({ lines = 3, className }: { lines?: number; className?: string }) {
  return (
    <div
      aria-hidden
      data-skeleton="card"
      className={cn(
        "flex flex-col gap-2 rounded-md border border-panel-line bg-panel-raised p-6",
        className,
      )}
    >
      <SkeletonLine size="xl" className="w-1/3" />
      {Array.from({ length: lines }, (_, index) => (
        <SkeletonLine key={index} className={index === lines - 1 ? "w-3/5" : undefined} />
      ))}
    </div>
  );
}
