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
  passwordBack,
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

/**
 * A new temporary password for an agent, then the password to hand over, once. The password is
 * this component's and not the row's: what Done takes off the screen has to leave the page's
 * memory too, and React keeps what a component that stays has held.
 */
export function PasswordStep({
  person: { id: agentId, name, email, active },
  action,
  pending,
  send,
  onGiven,
  onDone,
  onOver,
  onCancel,
  text,
}: StepProps & { onGiven: () => void }) {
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

  const words = text.setPassword;
  if (given !== null) {
    return (
      <Handover
        title={fill(words.done, name)}
        login={email}
        password={given}
        lines={active ? [words.share] : [words.share, fill(words.stillDeactivated, name)]}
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
      <div id={`${id}-effect`} className={SENTENCES}>
        <p>{fill(words.effect, name)}</p>
        {active ? null : <p>{words.staysDeactivated}</p>}
      </div>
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

/** Turning the account off, or on again, with a reason for the audit log. */
export function StatusStep({
  person: { id: agentId, name, password },
  to,
  action,
  pending,
  send,
  onDone,
  onOver,
  onCancel,
  text,
}: StepProps & { to: "deactivate" | "reactivate" }) {
  const id = useId();
  const [problem, setProblem] = useState<Problem | null>(null);
  const { title, submit } = text[to];
  // What comes back with the account is said before it does: its old password (#885).
  const effect =
    to === "deactivate" ? text.deactivate.effect : text.reactivate.effect[passwordBack(password)];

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
      <div className="flex max-w-prose flex-col gap-1">
        <Label htmlFor={`${id}-reason`}>{text.reason.label}</Label>
        <Textarea
          id={`${id}-reason`}
          name="reason"
          rows={2}
          maxLength={REASON_MAX_LENGTH}
          readOnly={pending}
          aria-describedby={`${id}-reason-hint`}
        />
        <p id={`${id}-reason-hint`} className="text-sm text-panel-muted">
          {text.reason.hint}
        </p>
      </div>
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

/** Right after a reactivation: the password the account had is back, so a new one is due. */
export function ReactivatedStep({
  person: { name, password },
  already,
  onSetPassword,
  onLater,
  text,
}: {
  person: Person;
  already: boolean;
  onSetPassword: () => void;
  onLater: () => void;
  text: AgentRowText;
}) {
  const id = useId();
  const { done, now, later } = text.reactivate;
  return (
    <div role="group" aria-labelledby={id} className={STEP}>
      <OpenedTitle id={id} describedBy={`${id}-now`}>
        {fill(already ? text.errors.already_active : done, name)}
      </OpenedTitle>
      <p id={`${id}-now`} className={SENTENCES}>
        {now[passwordBack(password)]}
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
