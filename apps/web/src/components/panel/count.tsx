"use client";

import { useLayoutEffect, useRef } from "react";

/** How long a count takes to reach its new value. */
export const COUNT_MS = 320;

/** Whether the reader asked for reduced motion (never, where there is no browser). */
export function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

/**
 * A count in tabular numerals. When it changes while on screen it runs from the old value to
 * the new one in COUNT_MS; under Reduce Motion it just changes. React always renders the real
 * value: the run only rewrites the text node in between, and ends on what React rendered.
 */
export function Count({
  value,
  locale,
  className,
}: {
  value: number;
  locale: string;
  className?: string;
}) {
  const node = useRef<HTMLSpanElement>(null);
  const shown = useRef(value);

  useLayoutEffect(() => {
    const from = shown.current;
    shown.current = value;
    const text = node.current?.firstChild;
    if (!text || from === value || prefersReducedMotion()) return;
    // Only a whole number runs: the steps between two of them are whole numbers too. Anything
    // else changes at once, as React rendered it.
    if (!Number.isInteger(from) || !Number.isInteger(value)) return;

    const format = new Intl.NumberFormat(locale);
    const began = performance.now();
    let frame = 0;
    const step = (now: number): void => {
      const progress = Math.min(1, (now - began) / COUNT_MS);
      shown.current = Math.round(from + (value - from) * (1 - (1 - progress) ** 3));
      text.nodeValue = format.format(shown.current);
      if (progress < 1) frame = requestAnimationFrame(step);
    };
    step(began); // before the first paint: the run starts from the old value, not the new one
    return () => cancelAnimationFrame(frame);
  }, [value, locale]);

  return (
    <span ref={node} className={`tabular-nums ${className ?? ""}`}>
      {new Intl.NumberFormat(locale).format(value)}
    </span>
  );
}
