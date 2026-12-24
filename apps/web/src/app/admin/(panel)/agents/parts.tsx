"use client";

import { type ComponentProps, useEffect, useRef, useState } from "react";

import { Button } from "@/components/panel/button";
import { cn } from "@/lib/utils";

import type { AgentField } from "./agents";

// What the new agent's form and the steps of a row share.

/** Text about someone: an account with no name goes by its address, one word that has to break. */
export const WORDS = "text-sm wrap-anywhere text-panel-ink";

/** Where the focus is, on text that takes it. */
const FOCUSED =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink";

/** Puts the focus in one of a form's fields. */
export function focusField(form: HTMLFormElement | null, name: AgentField): void {
  const field = form?.elements.namedItem(name);
  if (field instanceof HTMLElement) field.focus();
}

/**
 * The heading of what a press opened. It takes the focus, so what is about to happen, and to whom,
 * is read first, with the sentences in `describedBy`.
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
  useEffect(() => heading.current?.focus(), []);
  return (
    <h2
      ref={heading}
      id={id}
      tabIndex={-1}
      aria-describedby={describedBy}
      className={cn("text-base font-semibold wrap-anywhere text-panel-ink", FOCUSED)}
    >
      {children}
    </h2>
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

/**
 * Copies to the clipboard and says how that went, never what was copied. `select`: what to do when
 * the browser says no (no permission, or a browser inside another app), so that the person can.
 */
export function useCopy(text: { copied: string; copyFailed: string }, select: () => void) {
  const [said, say] = useState("");
  const copy = async (value: string): Promise<void> => {
    say("");
    try {
      await navigator.clipboard.writeText(value);
      say(text.copied);
    } catch {
      select();
      say(text.copyFailed);
    }
  };
  return { said, say, copy };
}
