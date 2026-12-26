"use client";

import { useActionState, useEffect, useId, useState } from "react";

import { Button } from "@/components/panel/button";
import { Label, Textarea } from "@/components/panel/field";

import type { ReviewError, ReviewState } from "./actions";
import { type Decision, REASON_MAX_LENGTH } from "./pros";

export type DecisionControlText = {
  label: string;
  approve: string;
  reject: string;
  /** Asked before an approval is sent, when `confirmApproval` is set. */
  approveQuestion: string;
  confirmApprove: string;
  confirmReject: string;
  cancel: string;
  reasonLabel: string;
  reasonHint: string;
  saving: string;
  saved: string;
  /** Announced with `saved` once a decision went through: what was decided. */
  decided: Record<Decision, string>;
  errors: Record<ReviewError, string>;
};

const initialState: ReviewState = { error: null, saved: false };

/**
 * Approve and reject, for a document or for the pro's profile, through a server action the
 * page binds to its ids. The staff session never reaches this component.
 *
 * A rejection always takes a second step: the reason, which the pro reads. An approval takes
 * one too when `confirmApproval` is set (the profile's), and goes straight through otherwise
 * (a document's). No button is ever `disabled`, so the keyboard focus never lands on a dead
 * control: a click while a decision is being saved is ignored, and the outcome is announced
 * (saving, then what was decided and saved, or the error).
 *
 * A decision that goes through takes its buttons away (it is no longer offered), and with them
 * the keyboard focus: `focusAfter` names the element that takes it instead (the document's or
 * the pro's heading, #463). The page keeps this control mounted when nothing is left to offer,
 * so its announcement stays.
 *
 * After an answer that says nothing of whether the decision was saved (`unconfirmed`, #953) the
 * page is read again. When only the other decision is offered then, the pro is as was asked: that
 * is said, never "try again" beside a button that does the opposite. When none is, somebody else
 * may have decided a document, so the message stays beside the document's own status.
 *
 * What went wrong is about the decision that was sent. It is not said under the question or the
 * reason of the other one, where "try again" would do the opposite, nor while a new one is saved.
 */
export function DecisionControl({
  action,
  offered,
  confirmApproval = false,
  focusAfter,
  text,
}: {
  action: (previous: ReviewState, form: FormData) => Promise<ReviewState>;
  /** The decisions that can still be taken: the current one is left out by the page. */
  offered: readonly Decision[];
  confirmApproval?: boolean;
  /** The id of the element that takes the focus once a decision went through. */
  focusAfter?: string;
  text: DecisionControlText;
}) {
  const [state, submit, pending] = useActionState(action, initialState);
  // The decision being sent: the announcement names it once it is saved.
  const [sent, setSent] = useState<Decision | null>(null);
  const send = (form: FormData) => {
    const decision = form.get("decision");
    setSent(decision === "approved" || decision === "rejected" ? decision : null);
    submit(form);
  };
  // Nobody knows whether it was saved, and it is not offered any more since the page was read again.
  const gone = state.error === "unconfirmed" && sent !== null && !offered.includes(sent);
  const settled = gone && offered.length > 0;
  useEffect(() => {
    if ((state.saved || gone) && focusAfter) document.getElementById(focusAfter)?.focus();
  }, [state, gone, focusAfter]);
  const [chosen, setChosen] = useState<Decision | null>(null);
  // The button that opened a step the user cancelled: it takes the focus back.
  const [returnTo, setReturnTo] = useState<Decision | null>(null);
  const reasonId = useId();
  // A decision that went through is no longer offered: back to the first step.
  const step = chosen !== null && offered.includes(chosen) ? chosen : null;
  const aboutThis = step === null || step === sent;
  const error = state.error && !settled && aboutThis && !pending ? text.errors[state.error] : null;
  const ignoreWhilePending = pending
    ? (event: { preventDefault: () => void }) => event.preventDefault()
    : undefined;
  const waiting = pending ? "cursor-default opacity-60" : undefined;
  const choose = (decision: Decision) => {
    if (pending) return;
    setChosen(decision);
    setReturnTo(null);
  };
  const cancel = () => {
    if (pending) return;
    setReturnTo(step);
    setChosen(null);
  };

  return (
    <form action={send} className="flex flex-col">
      {step === null ? (
        offered.length > 0 ? (
          <div role="group" aria-label={text.label} className="flex flex-wrap gap-2">
            {offered.map((decision) => {
              const asks = decision === "rejected" || confirmApproval;
              return (
                <Button
                  key={decision}
                  type={asks ? "button" : "submit"}
                  name={asks ? undefined : "decision"}
                  value={asks ? undefined : decision}
                  variant={decision === "approved" ? "primary" : "secondary"}
                  autoFocus={decision === returnTo}
                  aria-disabled={pending ? true : undefined}
                  onClick={asks ? () => choose(decision) : ignoreWhilePending}
                  className={waiting}
                >
                  {decision === "approved" ? text.approve : text.reject}
                </Button>
              );
            })}
          </div>
        ) : null
      ) : (
        // The second step, set apart on the sunken fill: what is asked, then confirm or cancel.
        <div className="flex flex-col gap-3 rounded-md bg-panel-sunken p-4">
          <input type="hidden" name="decision" value={step} />
          {step === "rejected" ? (
            <div className="flex flex-col gap-1">
              <Label htmlFor={reasonId}>{text.reasonLabel}</Label>
              <Textarea
                id={reasonId}
                name="reason"
                required
                rows={3}
                maxLength={REASON_MAX_LENGTH}
                autoFocus
                aria-describedby={`${reasonId}-hint`}
              />
              <p id={`${reasonId}-hint`} className="text-sm text-panel-muted">
                {text.reasonHint}
              </p>
            </div>
          ) : (
            <p className="text-sm font-semibold text-panel-ink">{text.approveQuestion}</p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              type="submit"
              variant="primary"
              autoFocus={step === "approved"}
              aria-disabled={pending ? true : undefined}
              onClick={ignoreWhilePending}
              className={waiting}
            >
              {step === "approved" ? text.confirmApprove : text.confirmReject}
            </Button>
            <Button type="button" variant="secondary" onClick={cancel}>
              {text.cancel}
            </Button>
          </div>
        </div>
      )}
      {/* Always rendered, empty while there is nothing to say, so what it says is announced. */}
      <p role="status" className="mt-3 text-sm text-panel-muted empty:mt-0">
        {pending
          ? text.saving
          : state.saved
            ? `${sent ? `${text.decided[sent]} ` : ""}${text.saved}`
            : settled
              ? text.decided[sent]
              : ""}
      </p>
      {error ? (
        <p role="alert" className="mt-3 text-sm font-semibold text-panel-danger">
          {error}
        </p>
      ) : null}
    </form>
  );
}
