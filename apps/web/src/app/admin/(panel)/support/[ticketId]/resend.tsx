"use client";

import { Check, TriangleAlert } from "lucide-react";
import { useActionState } from "react";

import { Button } from "@/components/ui/button";

import { resendReply, type ResendError, type ResendState } from "../actions";
import type { ReplyEmailStatus } from "../tickets";
import { useEmailOf, useTell } from "./keep-ticket";
import { orLost } from "./lost-answer";

export type ResendText = {
  failed: string;
  retry: string;
  sending: string;
  stillFailed: string;
  /** Nobody knows whether the new try sent it. */
  doubt: string;
  errors: Record<ResendError, string>;
};

const initialState: ResendState = { error: null, email: null, since: null };

/**
 * What became of a reply's email, under its text in the thread (#776): one line, and with an email
 * that was not delivered the button that tries again, unless nobody can be answered any more
 * (`answerable`). The try goes through the server action; the page then reads the ticket again, so
 * a reply that went out shows as sent. A refusal says why, and the button is offered again only
 * after a failure another try can get past (the API was not reached or failed): never after the
 * reply has had its most attempts, a daily limit was reached, or the reply went out, is being sent,
 * may have arrived, is gone or has no address left. The API tells none of this before a try, so the
 * page reads it from the refusal.
 *
 * A ticket that cannot be read again stays on screen (`KeepTicket`), and the line says what the
 * answer said (`useEmailOf`): never that an email was not delivered once it may have gone out.
 */
export function ReplyEmail({
  ticketId,
  replyId,
  read,
  answerable,
  status,
  text,
}: {
  ticketId: string;
  replyId: string;
  /** What the ticket says of it, as the page last read it. */
  read: ReplyEmailStatus;
  answerable: boolean;
  status: Record<Exclude<ReplyEmailStatus, "failed">, string>;
  text: ResendText;
}) {
  const [state, action, pending] = useActionState(
    orLost(resendReply.bind(null, ticketId, replyId), (maybe): ResendState => ({
      error: "unavailable",
      email: null,
      since: maybe ? { emails: { [replyId]: null } } : null,
    })),
    initialState,
  );
  useTell(state, state.since);
  const { email, told } = useEmailOf(replyId, read);
  // A refusal that says what became of the email is as old as that: a ticket read since wins.
  const gave = state.since?.emails?.[replyId] ?? null;
  const inForce = gave === null || (told && gave === email);
  const error = inForce && !pending ? state.error : null;

  if (email !== null && email !== "failed") {
    return error && gave ? (
      <p role="alert" className="text-sm font-semibold text-danger">
        {text.errors[error]}
      </p>
    ) : (
      <p className="flex items-start gap-1 text-sm text-gray-500">
        {email === "sent" ? (
          <Check aria-hidden className="mt-0.5 size-4 shrink-0 text-green-700" />
        ) : null}
        {status[email]}
      </p>
    );
  }

  const offered = answerable && (!inForce || state.error === null || state.error === "unavailable");
  return (
    <form action={action} className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        {email === "failed" ? (
          <p className="flex items-center gap-1 text-sm font-semibold text-danger">
            <TriangleAlert aria-hidden className="size-4 shrink-0" />
            {text.failed}
          </p>
        ) : null}
        {offered ? (
          <Button
            type="submit"
            size="sm"
            variant="secondary"
            aria-disabled={pending ? true : undefined}
            onClick={pending ? (event) => event.preventDefault() : undefined}
            className={pending ? "cursor-default opacity-60 max-md:h-12" : "max-md:h-12"}
          >
            {text.retry}
          </Button>
        ) : null}
        <p role="status" className="text-sm text-gray-500">
          {pending ? text.sending : state.email === "failed" ? text.stillFailed : ""}
        </p>
      </div>
      {/* Not while a new try is on its way: the same refusal again is then said again. */}
      {error ? (
        <p role="alert" className="text-sm font-semibold text-danger">
          {email === null && error === "unavailable" ? text.doubt : text.errors[error]}
        </p>
      ) : null}
    </form>
  );
}
