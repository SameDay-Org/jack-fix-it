"use client";

import { useRouter } from "next/navigation";
import { type ComponentProps, useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/panel/button";
import { cn } from "@/lib/utils";

import type { AgentField } from "./agents";

// What the new agent's form and the steps of a row share.

/** Text about someone: an account with no name goes by its address, one word that has to break. */
export const WORDS = "text-sm wrap-anywhere text-panel-ink";

/** Where the focus is, on text that takes it. */
const FOCUSED =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink";

/**
 * Has the list read again. Not with no network: the browser would then put its own page in place
 * of this one, and of anything that is still open in it.
 */
export function useReadAgain(): () => void {
  const { refresh } = useRouter();
  return useCallback(() => {
    if (navigator.onLine) refresh();
  }, [refresh]);
}

/**
 * Gives `to` the focus, unless the person has gone on to something else on the page: an answer can
 * take its time, and must not take them out of what they are typing, nor scroll the page away.
 * Says whether it did.
 */
export function takeFocus(to: Element | RadioNodeList | null | undefined): boolean {
  if (!(to instanceof HTMLElement)) return false;
  const at = document.activeElement;
  const here = to.closest("li") ?? to.closest("form"); // someone's row, or the new agent's form
  // Around `to` is nowhere in particular: what they pressed is gone, or they clicked on some text.
  if (at !== null && !at.contains(to) && !here?.contains(at)) return false;
  to.focus();
  return true;
}

/** Puts the focus in one of a form's fields. */
export function focusField(form: HTMLFormElement | null, name: AgentField): void {
  takeFocus(form?.elements.namedItem(name));
}

/**
 * The heading of what a press opened, or its answer. It takes the focus, so what is about to happen,
 * and to whom, is read first, with the sentences in `describedBy`. Someone who has gone on to
 * something else is told, and not moved.
 */
export function OpenedTitle({
  id,
  describedBy,
  children,
}: {
  id: string;
  describedBy: string;
  children: string;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [told, setTold] = useState("");
  useEffect(() => {
    if (!takeFocus(heading.current)) setTold(heading.current?.textContent ?? "");
  }, []);
  return (
    <>
      <h2
        ref={heading}
        id={id}
        tabIndex={-1}
        aria-describedby={describedBy}
        className={cn("text-base font-semibold wrap-anywhere text-panel-ink", FOCUSED)}
      >
        {children}
      </h2>
      <p role="status" className="sr-only">
        {told}
      </p>
    </>
  );
}

/** What is wrong. `quiet`: another line is being read out, and one at a time is enough. */
export function ErrorLine({
  quiet = false,
  className,
  ...props
}: ComponentProps<"p"> & { quiet?: boolean }) {
  return (
    <p
      role={quiet ? undefined : "alert"}
      className={cn("text-sm font-semibold wrap-anywhere text-panel-danger", FOCUSED, className)}
      {...props}
    />
  );
}

/** A form's two buttons. Neither is ever `disabled`, so the focus never lands on a dead one. */
export function FormButtons({
  pending,
  submit,
  submitting,
  cancel,
  onCancel,
}: {
  pending: boolean;
  submit: string;
  submitting: string;
  cancel: string;
  onCancel: () => void;
}) {
  return (
    <div className="flex flex-wrap gap-2">
      <Button
        type="submit"
        variant="primary"
        aria-disabled={pending ? true : undefined}
        className={pending ? "cursor-default opacity-60" : undefined}
      >
        {pending ? submitting : submit}
      </Button>
      <Button
        type="button"
        aria-disabled={pending ? true : undefined}
        onClick={() => {
          if (!pending) onCancel();
        }}
      >
        {cancel}
      </Button>
      {/* Always there, empty while there is nothing to say, so what it says is announced. */}
      <p role="status" className="sr-only">
        {pending ? submitting : ""}
      </p>
    </div>
  );
}

/** What a press came to, and how many times something was said. */
type Said = { words: string; times: number };

/**
 * The line that says it: always there, empty while there is nothing to say, so what it says is
 * announced. The same words a second time are put in again, or nobody would hear that press.
 */
export function SaidLine({ said: { words, times } }: { said: Said }) {
  return (
    <p role="status" className="text-sm text-panel-muted">
      <span key={times}>{words}</span>
    </p>
  );
}

/**
 * Copies to the clipboard and says how that went, never what was copied. `select`: what to do when
 * the browser says no (no permission, or a browser inside another app), so that the person can.
 *
 * The browser may answer late. Only the newest copy is heard, and only while what it copied is
 * still there: `replaced` is for when it no longer is, with what to say of that. And a refusal
 * selects nothing once the person has gone on to something else: they would type over it.
 */
export function useCopy(
  text: { copied: string; copyFailed: string; notCopied: string },
  select: () => void,
) {
  const [said, setSaid] = useState<Said>({ words: "", times: 0 });
  const say = (words: string) => setSaid(({ times }) => ({ words, times: times + 1 }));
  const latest = useRef(0);
  const replaced = (words: string) => {
    latest.current += 1;
    say(words);
  };
  const copy = async (value: string): Promise<void> => {
    replaced("");
    const mine = latest.current;
    const at = document.activeElement; // the button, in a browser whose press gives it the focus
    let copied = true;
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      copied = false;
    }
    if (mine !== latest.current) return;
    if (copied) say(text.copied);
    else if (document.activeElement !== at) say(text.notCopied);
    else {
      select();
      say(text.copyFailed);
    }
  };
  return { said, say, replaced, copy };
}
