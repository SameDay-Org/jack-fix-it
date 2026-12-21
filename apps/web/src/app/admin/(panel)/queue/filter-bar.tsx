"use client";

import { SlidersHorizontal } from "lucide-react";
import { type ReactNode, useId, useState } from "react";

import { buttonClass } from "@/components/panel/button";
import { WorkBar } from "@/components/panel/work-bar";

import { BAR_PHONE } from "./frame";

/**
 * The queue's filters as a toolbar that stays under the top bar while the list scrolls. From
 * 1024 px the fields are always there, on one line. On a phone five fields would take the
 * screen, so the bar is one button that opens them, and says how many filters are applied
 * while they are out of sight. The fields are the server's own form (`children`): opening and
 * closing sends nothing. Its height, which opening changes, is said to the block it heads so the
 * rows are scrolled clear of it when they take the focus, and when it would take more than its
 * share of the screen it scrolls away with the page instead (`WorkBar`).
 */
export function FilterBar({
  toggle,
  applied,
  children,
}: {
  toggle: string;
  /** "Applied: 2", or null when nothing filters the list. */
  applied: string | null;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <WorkBar>
      <div data-part="bar-phone" className={BAR_PHONE}>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
          className={buttonClass()}
        >
          <SlidersHorizontal aria-hidden className="size-4" />
          {toggle}
        </button>
        {applied ? <p className="text-sm text-panel-muted tabular-nums">{applied}</p> : null}
      </div>
      <div id={id} data-open={open} className={open ? "max-lg:pt-3" : "max-lg:hidden"}>
        {children}
      </div>
    </WorkBar>
  );
}
