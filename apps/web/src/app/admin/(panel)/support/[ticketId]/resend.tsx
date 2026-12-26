"use client";

import { TriangleAlert } from "lucide-react";
import { useActionState } from "react";

import { Button } from "@/components/ui/button";

import { resendReply, type ResendError, type ResendState } from "../actions";
import { useTell } from "./keep-ticket";

export type ResendText = {
  failed: string;
  retry: string;
  sending: string;
  stillFailed: string;
  errors: Record<ResendError, string>;
};

const initialState: ResendState = { error: null, email: null };

/**
 * The line of a reply whose email was not delivered, with the button that tries again (#776).
 * The try goes through the server action; the page then reads the ticket again, so a reply
 * that went out shows as sent and this line is gone. A refusal says why, and the button is
 * offered again only after a failure another try can get past (the API was not reached or
 * failed): never after the reply has had its most attempts, a daily limit was reached, or
 * the reply went out, is being sent, may have arrived, is gone or has no address left. The
 * API tells none of this before a try, so the page reads it from the refusal.
 */
export function Resend({
  ticketId,
  replyId,
  text,
}: {
  ticketId: string;
  replyId: string;
  text: ResendText;
}) {
  const [state, action, pending] = useActionState(
    resendReply.bind(null, ticketId, replyId),
    initialState,
  );
  // Whatever the answer, the thread on screen may not say what became of that email.
  useTell(state, state.error || state.email ? { lost: true } : null);
  const offered = state.error === null || state.error === "unavailable";

  return (
    <form action={action} className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <p className="flex items-center gap-1 text-sm font-semibold text-danger">
          <TriangleAlert aria-hidden className="size-4 shrink-0" />
          {text.failed}
        </p>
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
      {state.error && !pending ? (
        <p role="alert" className="text-sm font-semibold text-danger">
          {text.errors[state.error]}
        </p>
      ) : null}
    </form>
  );
}
