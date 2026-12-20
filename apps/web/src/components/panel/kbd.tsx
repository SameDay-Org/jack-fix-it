import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

const TONE = {
  light: "border-panel-control bg-panel-raised text-panel-ink",
  nav: "border-panel-nav-line bg-panel-nav-raised text-panel-nav-ink",
} as const;

/** A key of the keyboard as a keycap, for a shortcut hint: `nav` on the navy sidebar. */
export function Kbd({
  tone = "light",
  className,
  ...props
}: ComponentProps<"kbd"> & { tone?: keyof typeof TONE }) {
  return (
    <kbd
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded-xs border px-1 font-sans text-xs font-semibold",
        TONE[tone],
        className,
      )}
      {...props}
    />
  );
}
