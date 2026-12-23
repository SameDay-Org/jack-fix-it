"use client";

import { useState, useSyncExternalStore } from "react";

import type { HomeAnswer } from "./home";
import { AGE_TICK_MS } from "./live";

function subscribe(listener: () => void): () => void {
  const timer = setInterval(listener, AGE_TICK_MS);
  return () => clearInterval(timer);
}

/**
 * The time the board's ages are counted to (#778 AC5): the board's own clock when it was read
 * (the API's, so the server and the browser draw the same words), moved on by the reader's
 * clock in steps of AGE_TICK_MS for as long as that board stays on screen. Between two reads,
 * and while reads fail, "12 min ago" goes on counting and a row turns urgent when its time
 * comes, without waiting for the API to say so. `arrivedAt` is when the board reached the tab,
 * for one the browser brought back: its time away counts too.
 */
export function useBoardNow(answer: HomeAnswer | null, arrivedAt: number | undefined): number {
  // No step on the server, nor in the browser's first draw of what the server drew.
  const tick = useSyncExternalStore<number | null>(
    subscribe,
    () => Math.floor(Date.now() / AGE_TICK_MS),
    () => null,
  );
  // The step this board was first drawn at: the steps since then are what moved on.
  const [from, setFrom] = useState({ answer, tick });
  if (from.answer !== answer || (from.tick === null && tick !== null)) setFrom({ answer, tick });

  if (answer === null) return 0;
  const read = Date.parse(answer.generated_at);
  if (tick === null || from.tick === null || from.answer !== answer) return read;
  const away = arrivedAt === undefined ? 0 : Math.max(0, from.tick * AGE_TICK_MS - arrivedAt);
  return read + away + (tick - from.tick) * AGE_TICK_MS;
}
