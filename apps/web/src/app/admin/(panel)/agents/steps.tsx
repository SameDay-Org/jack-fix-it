"use client";

import { type FormEvent, useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/panel/button";
import { Label, Textarea } from "@/components/panel/field";
import { cn } from "@/lib/utils";

import { typedIn } from "../../change-password/change";
import {
  type AgentError,
  type Answer,
  FIELD_OF,
  fill,
  type Person,
  type Problem,
  REASON_MAX_LENGTH,
} from "./agents";
import { Handover } from "./handover";
import { ErrorLine, focusField, FormButtons, OpenedTitle, WORDS } from "./parts";
import { PasswordField } from "./password-field";
import type { AgentRowText } from "./text";
import type { Send } from "./use-send";

// What a row's button opens, each in the row: it says what it does and to whom, and asks again.

const STEP = "flex flex-col gap-4";
const SENTENCES = cn(WORDS, "flex max-w-prose flex-col gap-1");

/** The refusals after which there is nothing left to ask here: the row says them instead. */
const OVER: readonly AgentError[] = ["not_found", "already_inactive", "already_active"];

type StepProps = {
  person: Person;
  action: (agentId: string, typed: FormData) => Promise<Answer<true>>;
  pending: boolean;
  send: Send;
  onDone: () => void;
  onOver: (error: AgentError) => void;
  onCancel: () => void;
  text: AgentRowText;
};

/** Why an account is turned off, or on again: for the audit log. */
function ReasonField({ pending, text }: { pending: boolean; text: AgentRowText["reason"] }) {
  const id = useId();
  return (
    <div className="flex max-w-prose flex-col gap-1">
      <Label htmlFor={id}>{text.label}</Label>
      <Textarea
        id={id}
        name="reason"
        rows={2}
        maxLength={REASON_MAX_LENGTH}
        readOnly={pending}
        aria-describedby={`${id}-hint`}
      />
      <p id={`${id}-hint`} className="text-sm text-panel-muted">
        {text.hint}
      </p>
    </div>
  );
}

/**
 * A new temporary password for an agent, then the password to hand over, once. Turning an account
 * on again is the same step with a reason: the API takes no reactivation without a new password
 * (#885). The password is this component's and not the row's: what Done takes off the screen has to
 * leave the page's memory too, and React keeps what a component that stays has held.
 */
export function PasswordStep({
  person: { id: agentId, name, email, active },
  to,
  action,
  pending,
  send,
  onGiven,
  onDone,
  onOver,
  onCancel,
  text,
}: StepProps & { to: "setPassword" | "reactivate"; onGiven: () => void }) {
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [press, setPress] = useState(0); // the one `problem` answers
  const [given, setGiven] = useState<string | null>(null);
  const onField = problem !== null && FIELD_OF[problem.error] !== undefined;
  // Once the sentence is on screen, so the field is read out with it.
  useEffect(() => {
    if (onField) focusField(form.current, "temporary_password");
  }, [problem, onField]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    // Sent from here and not as the form's `action`: React empties such a form after each answer.
    event.preventDefault();
    if (pending) return;
    setPress((count) => count + 1);
    const typed = new FormData(event.currentTarget);
    const password = typedIn(typed, "temporary_password");
    if (password === "") {
      setProblem({ error: "temporary_password", amount: null });
      return;
    }
    setProblem(null);
    send(
      typed,
      (form) => action(agentId, form),
      ({ problem: refusal }) => {
        if (refusal === null) {
          setGiven(password);
          onGiven();
        } else if (OVER.includes(refusal.error)) onOver(refusal.error);
        else setProblem(refusal);
      },
    );
  };

  const words = text[to];
  // Someone else has turned the account off since this step was opened. The API sets the password
  // all the same, and then the reactivation refuses that very one.
  const off = to === "setPassword" && !active ? fill(text.setPassword.off, name) : null;
  if (given !== null) {
    return (
      <Handover
        title={fill(words.done, name)}
        login={email}
        password={given}
        lines={[off ?? text.share]}
        onDone={onDone}
        text={text.handover}
      />
    );
  }
  const sentence = problem && fill(words.errors[problem.error], name, problem.amount);
  return (
    <form
      ref={form}
      method="post"
      autoComplete="off" // a shown password is a text field: see `PasswordField`
      onSubmit={submit}
      noValidate
      aria-labelledby={id}
      className={STEP}
    >
      {/* No name: whose password it is, for a password manager only, so that it never takes it for
          the viewer's own. */}
      <input type="text" autoComplete="username" defaultValue={email} readOnly hidden />
      <OpenedTitle id={id} describedBy={`${id}-effect`}>
        {fill(words.title, name)}
      </OpenedTitle>
      <p id={`${id}-effect`} className={SENTENCES}>
        {off ?? fill(words.effect, name)}
      </p>
      <div className={SENTENCES}>
        <p>
          <span className="text-panel-muted">{text.columns.email}: </span>
          {email}
        </p>
        <p className="text-panel-muted">{text.mailbox}</p>
      </div>
      <PasswordField
        pending={pending}
        error={onField ? sentence : null}
        press={press}
        text={text.passwordField}
      />
      {to === "reactivate" ? <ReasonField pending={pending} text={text.reason} /> : null}
      {sentence !== null && !onField ? <ErrorLine>{sentence}</ErrorLine> : null}
      <FormButtons
        pending={pending}
        submit={words.submit}
        submitting={text.saving}
        cancel={text.cancel}
        onCancel={onCancel}
      />
    </form>
  );
}

/** Turning the account off. */
export function DeactivateStep({
  person: { id: agentId, name },
  action,
  pending,
  send,
  onDone,
  onOver,
  onCancel,
  text,
}: StepProps) {
  const id = useId();
  const [problem, setProblem] = useState<Problem | null>(null);
  const { title, effect, submit } = text.deactivate;

  return (
    <form
      method="post"
      onSubmit={(event) => {
        event.preventDefault();
        if (pending) return;
        setProblem(null);
        send(
          new FormData(event.currentTarget),
          (typed) => action(agentId, typed),
          ({ problem: refusal }) => {
            if (refusal === null) onDone();
            else if (OVER.includes(refusal.error)) onOver(refusal.error);
            else setProblem(refusal);
          },
        );
      }}
      noValidate
      aria-labelledby={id}
      className={STEP}
    >
      <OpenedTitle id={id} describedBy={`${id}-effect`}>
        {fill(title, name)}
      </OpenedTitle>
      <p id={`${id}-effect`} className={SENTENCES}>
        {fill(effect, name)}
      </p>
      <ReasonField pending={pending} text={text.reason} />
      {problem !== null ? <ErrorLine>{fill(text.errors[problem.error], name)}</ErrorLine> : null}
      <FormButtons
        pending={pending}
        submit={submit}
        submitting={text.saving}
        cancel={text.cancel}
        onCancel={onCancel}
      />
    </form>
  );
}

/**
 * The account that was to be turned on was on already: thanks to someone else, or to an earlier
 * press whose answer was lost. Nobody can say here which password it has, so the one that was
 * typed is not handed over, and another can be set.
 */
export function AlreadyActiveStep({
  name,
  onSetPassword,
  onLater,
  text,
}: {
  name: string;
  onSetPassword: () => void;
  onLater: () => void;
  text: AgentRowText;
}) {
  const id = useId();
  const { already, later } = text.reactivate;
  return (
    <div role="group" aria-labelledby={id} className={STEP}>
      <OpenedTitle id={id} describedBy={`${id}-already`}>
        {fill(text.errors.already_active, name)}
      </OpenedTitle>
      <p id={`${id}-already`} className={SENTENCES}>
        {already}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="primary" onClick={onSetPassword}>
          {text.setPassword.action}
        </Button>
        <Button type="button" onClick={onLater}>
          {later}
        </Button>
      </div>
    </div>
  );
}
