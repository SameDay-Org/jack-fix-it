"use client";

import { Component, type ReactNode, useActionState, useEffect, useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/input";

import { type ReplyError, type ReplyState, sendReply } from "../actions";
import { REPLY_MAX_LENGTH, type Reply, type ReplyEmailStatus } from "../tickets";
import { AsRead, useTell } from "./keep-ticket";

export type ReplyFormText = {
  label: string;
  /** Where the email goes: the visitor's address, or "the account's email" (never printed). */
  to: ReactNode;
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

// Two to six lines of text, plus the padding and border around them (6.5 spacing steps): in
// steps, not rem, so the field grows with the page from 1440 px as its text does.
const FIELD =
  "field-sizing-content max-h-[calc(6lh+--spacing(6.5))] min-h-[calc(2lh+--spacing(6.5))] w-full resize-none rounded-md border border-gray-500/30 bg-white px-4 py-3 text-base text-navy-900 outline-none focus-visible:border-green-700 focus-visible:ring-2 focus-visible:ring-green-700/30 aria-invalid:border-danger";

type ReplyFormProps = {
  ticketId: string;
  /** Made by the page for this form: with the text it is the reply's Idempotency-Key. */
  nonce: string;
  /** What the thread above says became of each reply's email, as the page last read it. */
  thread: readonly Pick<Reply, "id" | "email_status">[];
  text: ReplyFormText;
};

/** What the form holds, kept for the form drawn again after a failure. */
type Kept = { text: string; nonce: string };

type KeepReplyProps = {
  children: (kept: Kept | null, keep: (kept: Kept) => void, ready: () => void) => ReactNode;
};

/**
 * Keeps a reply's text when the browser could not hand it to the server: the staff member's
 * own connection dropped, or a new deploy no longer knows the page's action. The action's
 * promise is then rejected and React throws it to the nearest error boundary, which would be
 * the panel's error page, and the text typed would be gone. This one draws the form again with
 * that text, its nonce (the same text sent again is the same reply to the API) and the
 * message that the server could not be reached. An error while the form first draws is no
 * action's: it goes on to the panel's error page, as before.
 */
class KeepReply extends Component<KeepReplyProps, { error: unknown }> {
  override state: { error: unknown } = { error: null };
  private kept: Kept | null = null;
  private latest: Kept | null = null;
  private up = false;
  private handled: unknown = null;

  static getDerivedStateFromError(error: unknown) {
    return { error };
  }

  private readonly keep = (kept: Kept) => {
    this.latest = kept;
  };

  private readonly ready = () => {
    this.up = true;
  };

  override render() {
    const { error } = this.state;
    if (error !== null && error !== this.handled) {
      if (!this.up) throw error;
      this.handled = error;
      this.kept = this.latest;
      this.up = false;
    }
    return this.props.children(this.kept, this.keep, this.ready);
  }
}

/**
 * The reply to a ticket (#776): a text of up to REPLY_MAX_LENGTH characters that goes by email
 * to the person who wrote it, through the server action. The field grows with its text up to
 * six lines and counts what is left. The button is never `disabled` (it keeps the keyboard's
 * focus, as the status control does): blank or while sending, a click sends nothing. A reply
 * that was not stored keeps its text and says why, even when the browser could not reach the
 * server at all (`KeepReply`); one that was clears the field, and the page reads the ticket
 * again, so the thread shows it with no full reload. The line under the button says what
 * became of that reply's email only while the thread says the same: a new try that delivers
 * it takes the line away, so the page never says two things of one email.
 */
export function ReplyForm(props: ReplyFormProps) {
  return (
    <KeepReply>
      {(kept, keep, ready) => <ReplyFields {...props} kept={kept} keep={keep} ready={ready} />}
    </KeepReply>
  );
}

function ReplyFields({
  ticketId,
  nonce,
  thread,
  text,
  kept,
  keep,
  ready,
}: ReplyFormProps & {
  kept: Kept | null;
  keep: (kept: Kept) => void;
  ready: () => void;
}) {
  const id = useId();
  const [state, action, pending] = useActionState(sendReply.bind(null, ticketId), {
    error: kept ? "unavailable" : null,
    sent: 0,
    email: null,
    replyId: null,
    nonce: kept?.nonce ?? nonce,
    text: kept?.text ?? "",
  } satisfies ReplyState);
  const [body, setBody] = useState(state.text);
  useEffect(ready, [ready]);
  useEffect(() => {
    keep({ text: body, nonce: state.nonce });
  }, [keep, body, state.nonce]);
  // Each reply stored clears the field (a state that follows the action's answer).
  const [cleared, setCleared] = useState(state.sent);
  if (state.sent !== cleared) {
    setCleared(state.sent);
    setBody("");
  }
  // The form's last answer, held against the thread as it reads now: the email of a reply
  // that "was not delivered" may since have gone out (Try again), and one "being sent" ends.
  const shown = thread.find((reply) => reply.id === state.replyId)?.email_status ?? state.email;
  const done = state.email !== null && shown === state.email ? text.done[state.email] : "";
  // A reply that was stored is not in a thread read before it. One that may have been has its text
  // here still, and may have moved the ticket's status. An account that may not answer, or a ticket
  // that is gone, keeps nothing.
  const doubt = state.error === "unavailable" ? { status: null } : null;
  const refused = state.error === "forbidden" || state.error === "not_found";
  useTell(state, state.email || refused ? { lost: true } : doubt);
  const idle = pending || body.trim() === "";
  // Not while a new try is on its way: the same refusal again is then said again.
  const error = state.error && !pending ? text.errors[state.error] : null;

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
          readOnly={pending}
          value={body}
          onChange={(event) => setBody(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={`${id}-to ${id}-count${error ? ` ${id}-error` : ""}`}
          className={FIELD}
        />
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-sm text-gray-500">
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
      {text.closedNote ? (
        <AsRead>
          <p className="text-sm text-gray-500">{text.closedNote}</p>
        </AsRead>
      ) : null}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button
          type="submit"
          aria-disabled={idle ? true : undefined}
          aria-describedby={`${id}-to`}
          onClick={idle ? (event) => event.preventDefault() : undefined}
          className={idle ? "cursor-default opacity-60 max-md:h-12" : "max-md:h-12"}
        >
          {text.send}
        </Button>
        <p role="status" className="text-sm text-gray-500">
          {pending ? text.sending : done}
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
