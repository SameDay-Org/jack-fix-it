"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

import { BAR, BAR_HEIGHT, STICK_SHARE } from "./work-list";

/**
 * A work list's bar (`BAR`), which says its own height, as it is drawn now, to the block it
 * heads (`BAR_HEIGHT` on `WORK`): the rows read it to scroll clear of the bar when they take
 * the focus (WCAG 2.4.11), whether the bar opens (the queue's fields on a phone) or wraps (long
 * tabs in Spanish). When it would take more than its share of the screen (`STICK_SHARE`) it
 * stops staying put and scrolls away with the page, covering nothing; if that leaves it above
 * the screen (opened in the middle of the list) it is brought back into view. It takes the
 * height back when it goes, so no stale one is left behind.
 */
export function WorkBar({ className, children }: { className?: string; children: ReactNode }) {
  const [sticks, setSticks] = useState(true);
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
    // It stopped staying put where it was stuck: its place in the page may be above the screen,
    // so it is brought back under the top bar.
    const top = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0;
    if (element.getBoundingClientRect().top < top) element.scrollIntoView({ block: "start" });
  }, [sticks]);
  return (
    <div ref={bar} data-part="bar" data-sticks={sticks} className={cn(BAR, className)}>
      {children}
    </div>
  );
}
