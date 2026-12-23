"use client";

import { TriangleAlert } from "lucide-react";
import { useActionState } from "react";

import { Button } from "@/components/ui/button";

import { resendReply, type ResendError, type ResendState } from "../actions";

export type ResendText = {
  failed: string;
  retry: string;
  sending: string;
  stillFailed: string;
  errors: Record<ResendError, string>;
};

/** After these a new try cannot work: the button goes, the reason stays. */
export const NO_MORE: readonly ResendError[] = [
  "attempt_limit",
  "already_sent",
  "sending",
  "unconfirmed",
  "no_recipient",
  "not_found",
];

const initialState: ResendState = { error: null, email: null };

/**
 * The line of a reply whose email was not delivered, with the button that tries again (#776).
 * The try goes through the server action; the page then reads the ticket again, so a reply
 * that went out shows as sent and this line is gone. A refusal says why, and when another try
 * cannot work (the reply has had its most attempts, went out meanwhile, is being sent, may
 * have arrived, is gone, or has no address left) the button is not offered again.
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
  const offered = state.error === null || !NO_MORE.includes(state.error);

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
      {state.error ? (
        <p role="alert" className="text-sm font-semibold text-danger">
          {text.errors[state.error]}
        </p>
      ) : null}
    </form>
  );
}
