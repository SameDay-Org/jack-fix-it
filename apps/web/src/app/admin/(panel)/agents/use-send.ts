"use client";

import { unstable_isUnrecognizedActionError, unstable_rethrow } from "next/navigation";
import { useRef, useTransition } from "react";

import type { Answer } from "./agents";

const UNCONFIRMED: Answer<never> = {
  done: null,
  problem: { error: "unconfirmed", amount: null },
};

/** Sends what a form holds to a server action, and hands its answer on. */
export type Send = <Done>(
  typed: FormData,
  action: (typed: FormData) => Promise<Answer<Done>>,
  answered: (answer: Answer<Done>) => void,
) => void;

/**
 * One request per press, with an answer for each; a press while one is out does nothing.
 *
 * A request that never came back may have gone through, and the page says so until the API answers
 * another try of the same `step`. Nothing is sent again from here, and the page is not asked for
 * again: with no network the browser would put its own page in place of what was typed. Pressing
 * again is the way to know, and what the page says to do: the API refuses a second creation and a
 * second change of the same kind, and a password can be set twice.
 */
export function useSend(step: string): { pending: boolean; send: Send } {
  const sending = useRef(false);
  /** The step with a request that may have gone through, and no answer from the API since. */
  const unsure = useRef<string | null>(null);
  const [pending, startTransition] = useTransition();

  const send: Send = (typed, action, answered) => {
    if (sending.current) return;
    sending.current = true;
    startTransition(async () => {
      let answer: Awaited<ReturnType<typeof action>> = UNCONFIRMED;
      try {
        answer = await action(typed);
      } catch (failure) {
        unstable_rethrow(failure); // the answer is another page: the sign-in
        // The page is older than the deploy that answers, which does not know its action: no try
        // from here can work, and the error screen's reads the page again.
        if (unstable_isUnrecognizedActionError(failure)) throw failure;
      } finally {
        sending.current = false;
        // Next's router keeps the last action, with what it was given, until the next navigation.
        typed.delete("temporary_password");
      }
      // Nothing changed with this try, but the one before it may have changed it.
      if (unsure.current === step && answer.problem?.error === "unavailable") answer = UNCONFIRMED;
      unsure.current = answer.problem?.error === "unconfirmed" ? step : null;
      answered(answer);
    });
  };

  return { pending, send };
}
