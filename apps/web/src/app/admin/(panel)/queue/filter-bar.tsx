"use client";

import { SlidersHorizontal } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { buttonClass } from "@/components/panel/button";

import { BAR, BAR_HEIGHT, BAR_PHONE, STICK_SHARE } from "./frame";

/**
 * The queue's filters as a toolbar that stays under the top bar while the list scrolls. From
 * 1024 px the fields are always there, on one line. On a phone five fields would take the
 * screen, so the bar is one button that opens them, and says how many filters are applied
 * while they are out of sight. The fields are the server's own form (`children`): opening and
 * closing sends nothing. Its height, which opening changes, is said to the block it heads so the
 * rows are scrolled clear of it when they take the focus (`BAR_HEIGHT`); when it would take
 * more than its share of the screen (`STICK_SHARE`) it stops staying put and scrolls away with
 * the page instead, and if that leaves it above the screen it is brought back into view.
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
  const [sticks, setSticks] = useState(true);
  const id = useId();
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = bar.current;
    const block = element?.parentElement;
    if (!element || !block) return;
    const measure = (): void => {
      const height = Math.ceil(element.getBoundingClientRect().height);
      const fits = height <= window.innerHeight * STICK_SHARE;
      // A bar that scrolls away with the page covers nothing: the rows need no room for it.
      block.style.setProperty(BAR_HEIGHT, `${fits ? height : 0}px`);
      setSticks(fits);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
      block.style.removeProperty(BAR_HEIGHT);
    };
  }, []);
  useEffect(() => {
    const element = bar.current;
    if (sticks || !element) return;
    // It stopped staying put where it was stuck (opened in the middle of the list): its place in
    // the page may be above the screen, so it is brought back under the top bar.
    const top = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0;
    if (element.getBoundingClientRect().top < top) element.scrollIntoView({ block: "start" });
  }, [sticks]);
  return (
    <div ref={bar} data-part="bar" data-sticks={sticks} className={BAR}>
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
    </div>
  );
}
