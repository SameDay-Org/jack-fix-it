"use client";

import { useState, useSyncExternalStore } from "react";

import type { HomeAnswer } from "./home";
import { AGE_TICK_MS } from "./live";

/**
 * How far one board's ages have moved on since it was drawn: nothing on the server nor in the
 * browser's first draw of what the server drew, then one AGE_TICK_MS for each that passes with
 * the board on screen. It is counted from the moment the board is drawn, not from the clock's
 * half minutes: an age never runs ahead of the time, so the next board never takes it back.
 * `arrivedAt` is when the board first reached the tab, for one the browser brought back: its
 * time away counts too, once.
 */
function movedOn(arrivedAt: number | undefined) {
  let away: number | null = null;
  let steps = 0;
  return {
    subscribe(listener: () => void): () => void {
      away ??= arrivedAt === undefined ? 0 : Math.max(0, Date.now() - arrivedAt);
      const timer = setInterval(() => {
        steps += 1;
        listener();
      }, AGE_TICK_MS);
      return () => clearInterval(timer);
    },
    moved: () => (away ?? 0) + steps * AGE_TICK_MS,
  };
}

/**
 * The time the board's ages are counted to (#778 AC5): the board's own clock when it was read
 * (the API's, so the server and the browser draw the same words), moved on by the reader's
 * clock in steps of AGE_TICK_MS for as long as that board stays on screen. Between two reads,
 * and while reads fail, "12 min ago" goes on counting and a row turns urgent when its time
 * comes, without waiting for the API to say so.
 */
export function useBoardNow(answer: HomeAnswer | null, arrivedAt: number | undefined): number {
  // One count per board: a new read starts from its own clock again.
  const [of, setOf] = useState(() => ({ answer, count: movedOn(arrivedAt) }));
  if (of.answer !== answer) setOf({ answer, count: movedOn(arrivedAt) });
  const moved = useSyncExternalStore(of.count.subscribe, of.count.moved, () => 0);
  return answer === null ? 0 : Date.parse(answer.generated_at) + moved;
}
