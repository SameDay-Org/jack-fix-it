"use client";

import { useSyncExternalStore } from "react";

import type { GreetingText } from "./copy";

const subscribe = () => () => {};

function partOfDay(hour: number): "morning" | "afternoon" | "evening" {
  if (hour < 12) return "morning";
  return hour < 18 ? "afternoon" : "evening";
}

/**
 * "Good evening, Sam." by the hour on the reader's own clock. The server does not know that
 * clock, so it says "Hello, Sam."; the browser swaps in the part of the day once it takes over.
 */
export function Greeting({ text }: { text: GreetingText }) {
  return useSyncExternalStore(
    subscribe,
    () => text[partOfDay(new Date().getHours())],
    () => text.neutral,
  );
}
