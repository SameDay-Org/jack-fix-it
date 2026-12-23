"use client";

import { useActionState, useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/input";

import { type ReplyError, type ReplyState, sendReply } from "../actions";
import { REPLY_MAX_LENGTH, type ReplyEmailStatus } from "../tickets";

export type ReplyFormText = {
  label: string;
  /** Where the email goes: the visitor's address, or "the account's email" (never printed). */
  to: string;
  /** A visitor's address was typed by them and checked by nobody; null for an account. */
  unverified: string | null;
  /** The word a screen reader hears after the count: "120 / 2000 characters". */
  characters: string;
  send: string;
  sending: string;
  /** Said on a closed ticket: replying keeps it closed. */
  closedNote: string | null;
  done: Record<ReplyEmailStatus, string>;
  errors: Record<ReplyError, string>;
};

const FIELD =
  "field-sizing-content max-h-[calc(6lh+1.625rem)] min-h-[calc(2lh+1.625rem)] w-full resize-none rounded-md border border-gray-500/30 bg-white px-4 py-3 text-base text-navy-900 outline-none focus-visible:border-green-700 focus-visible:ring-2 focus-visible:ring-green-700/30 aria-invalid:border-danger";

/**
 * The reply to a ticket (#776): a text of up to REPLY_MAX_LENGTH characters that goes by email
 * to the person who wrote it, through the server action. The field grows with its text up to
 * six lines and counts what is left. The button is never `disabled` (it keeps the keyboard's
 * focus, as the status control does): blank or while sending, a click sends nothing. A reply
 * that was not stored keeps its text and says why; one that was clears the field, and the page
 * reads the ticket again, so the thread shows it with no full reload.
 */
export function ReplyForm({
  ticketId,
  nonce,
  text,
}: {
  ticketId: string;
  /** Made by the page for this form: with the text it is the reply's Idempotency-Key. */
  nonce: string;
  text: ReplyFormText;
}) {
  const id = useId();
  const [state, action, pending] = useActionState(sendReply.bind(null, ticketId), {
    error: null,
    sent: 0,
    email: null,
    nonce,
    text: "",
  } satisfies ReplyState);
  const [body, setBody] = useState(state.text);
  // Each reply stored clears the field (a state that follows the action's answer).
  const [cleared, setCleared] = useState(state.sent);
  if (state.sent !== cleared) {
    setCleared(state.sent);
    setBody("");
  }
  const idle = pending || body.trim() === "";
  const error = state.error ? text.errors[state.error] : null;

  return (
    <form action={action} className="flex flex-col gap-3">
      <input type="hidden" name="nonce" value={state.nonce} />
      <div className="flex flex-col gap-1">
        <Label htmlFor={`${id}-body`}>{text.label}</Label>
        <textarea
          id={`${id}-body`}
          name="body"
          required
          rows={2}
          maxLength={REPLY_MAX_LENGTH}
          value={body}
          onChange={(event) => setBody(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={`${id}-to ${id}-count${error ? ` ${id}-error` : ""}`}
          className={FIELD}
        />
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1 text-sm text-gray-500">
          <p id={`${id}-to`} className="min-w-0 wrap-anywhere">
            {text.to}
            {text.unverified ? ` ${text.unverified}` : null}
          </p>
          <p id={`${id}-count`} className="shrink-0 tabular-nums">
            {body.length} / {REPLY_MAX_LENGTH}
            <span className="sr-only"> {text.characters}</span>
          </p>
        </div>
      </div>
      {text.closedNote ? <p className="text-sm text-gray-500">{text.closedNote}</p> : null}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button
          type="submit"
          aria-disabled={idle ? true : undefined}
          onClick={idle ? (event) => event.preventDefault() : undefined}
          className={idle ? "cursor-default opacity-60 max-md:h-12" : "max-md:h-12"}
        >
          {text.send}
        </Button>
        <p role="status" className="text-sm text-gray-500">
          {pending
            ? text.sending
            : state.error === null && state.email
              ? text.done[state.email]
              : ""}
        </p>
      </div>
      {error ? (
        <p id={`${id}-error`} role="alert" className="text-sm font-semibold text-danger">
          {error}
        </p>
      ) : null}
    </form>
  );
}
