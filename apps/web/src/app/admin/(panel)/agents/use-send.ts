"use client";

import { unstable_isUnrecognizedActionError, unstable_rethrow } from "next/navigation";
import { useEffect, useRef, useState, useTransition } from "react";

import type { Answer } from "./agents";
import { useReadAgain } from "./parts";

const UNCONFIRMED: Answer<never> = {
  done: null,
  problem: { error: "unconfirmed", amount: null },
  at: 0,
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
 * A request that never came back, or came back with an error of the server's own (a 5xx), may have
 * gone through, and the page says so until the API answers another try of the same `step`. Nothing
 * is sent again from here. Pressing again is the way to know, and what the page says to do: the API
 * refuses a second creation and a second change of the same kind, and a password can be set twice.
 *
 * After one, the list may be old, and it is read again once nothing is open any more: before that,
 * what was typed could go with the page, and the next step may be a password. Whatever another try
 * was told, since a refusal is about that try alone (#887); unless it went through, and then the
 * list is read for that.
 *
 * `step` names what is open; it is empty when nothing is, and for a control that sends by itself
 * inside something that is open (#726): what that one left in doubt, it tells with its `doubt()`.
 */
export function useSend(step: string): { pending: boolean; send: Send; doubt: () => void } {
  const sending = useRef(false);
  /** The steps with a request that may have gone through, and no answer from the API since. */
  const unsure = useRef<readonly string[]>([]);
  /** A request never came back and none went through since: the list is to be read again. */
  const lost = useRef(false);
  // From the press to the answer. The transition lasts longer: until the page that an answer brings
  // is drawn, and until every other row's request has ended.
  const [pending, setPending] = useState(false);
  const [, startTransition] = useTransition();
  const readAgain = useReadAgain();
  const open = step !== "";
  useEffect(
    () => () => {
      // With no network it would not be read: that is left for the next thing that is closed.
      if (!open || !lost.current || !navigator.onLine) return;
      lost.current = false;
      readAgain();
    },
    [open, readAgain],
  );

  const send: Send = (typed, action, answered) => {
    if (sending.current) return;
    sending.current = true;
    setPending(true);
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
      const before = unsure.current.includes(step);
      if (before && answer.problem?.error === "unavailable") answer = UNCONFIRMED;
      const others = unsure.current.filter((other) => other !== step);
      const unconfirmed = answer.problem?.error === "unconfirmed";
      unsure.current = unconfirmed ? [...others, step] : others;
      lost.current = answer.problem !== null && (lost.current || unconfirmed);
      setPending(false);
      answered(answer);
    });
  };

  const doubt = () => {
    lost.current = true;
  };

  return { pending, send, doubt };
}
