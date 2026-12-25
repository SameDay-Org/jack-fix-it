"use client";

import { useRouter } from "next/navigation";
import {
  type ComponentProps,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";

import { Button } from "@/components/panel/button";
import { cn } from "@/lib/utils";

import type { AgentField } from "./agents";

// What the new agent's form and the steps of a row share.

/** Text about someone: an account with no name goes by its address, one word that has to break. */
export const WORDS = "text-sm wrap-anywhere text-panel-ink";

/** A field that is not to be changed now, and must not look as if it could be. */
export const LOCKED = "cursor-default bg-panel-sunken text-panel-muted";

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
      {/* As it opened. A title that changes is no news of its own: the sentences below it are. */}
      <p role="status" className="sr-only">
        {told === children ? told : ""}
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

/** What a press came to, how many times something was said, and the copy it is about: 0 is none. */
type Said = { words: string; times: number; copy: number };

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

// The page has one clipboard, whatever is open in it: the number of its newest copy, and who asks.
let newest = 0;
const boxes = new Set<() => void>();
function nextCopy(): number {
  newest += 1;
  for (const box of boxes) box();
  return newest;
}
function followCopies(box: () => void): () => void {
  boxes.add(box);
  return () => boxes.delete(box);
}
const newestCopy = (): number => newest;

/**
 * Copies to the clipboard and says how that went, never what was copied. `select`: what to do when
 * the browser says no (no permission, or a browser inside another app), so that the person can.
 *
 * The browser may answer late. Only the newest copy of the page is heard, and only while what it
 * copied is still there: `replaced` is for when it no longer is, with what to say of that. And a
 * refusal selects nothing once the person has gone on to something else: they would type over it.
 */
export function useCopy(text: { copied: string; copyFailed: string }, select: () => void) {
  const [said, setSaid] = useState<Said>({ words: "", times: 0, copy: 0 });
  const say = (words: string, copy: number) =>
    setSaid(({ times }) => ({ words, times: times + 1, copy }));
  const last = useSyncExternalStore(followCopies, newestCopy, newestCopy);
  const mine = useRef(0); // the copy whose answer is still of what is there

  const replaced = (words: string) => {
    mine.current = 0;
    say(words, 0);
  };
  const copy = async (value: string): Promise<void> => {
    const number = nextCopy();
    mine.current = number;
    const at = document.activeElement; // the button, in a browser whose press gives it the focus
    let copied = true;
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      copied = false;
    }
    if (number !== newest || number !== mine.current) return;
    if (!copied && document.activeElement === at) select();
    say(copied ? text.copied : text.copyFailed, number);
  };
  // What was said of an older copy goes: until the newest one is answered, nobody knows which
  // password the clipboard has.
  const now = said.copy === 0 || said.copy === last ? said : { ...said, words: "" };
  return { said: now, replaced, copy };
}
