import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

import { ROW_DENSITY, type Density } from "./list-row";

// A gray block with a sheen passing over it. Under Reduce Motion the sheen never starts (it
// rests outside the block), so the block is simply still.
const BLOCK =
  "relative block overflow-hidden rounded-xs bg-panel-skeleton after:absolute after:inset-0 after:-translate-x-full after:animate-panel-sheen after:bg-linear-to-r after:from-transparent after:via-panel-raised/70 after:to-transparent";

/** A line of text takes its line's full height, so the real text lands where the bar was. */
const LINE = {
  xs: "my-[3px] h-2.5", // text-xs, 12/16
  sm: "my-1 h-3", // text-sm, 14/20
  xl: "my-1 h-5", // text-xl, 20/28
  "2xl": "my-1 h-6", // text-2xl, 24/32
} as const;

/** A placeholder block of any size (`className` gives it one). Hidden from screen readers. */
export function Skeleton({ className, ...props }: ComponentProps<"span">) {
  return <span aria-hidden className={cn(BLOCK, className)} {...props} />;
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

/** The box of a `Stat`: its label, its value and, with `delta`, the change under it. */
export function SkeletonStat({
  delta = false,
  className,
}: {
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
      <SkeletonLine size="xs" className="w-24" />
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
