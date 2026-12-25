"use client";

import {
  type ComponentProps,
  type FormEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";

import { Button } from "@/components/panel/button";
import { PANEL } from "@/components/panel/detail";
import { Input, Label, Select } from "@/components/panel/field";
import { PageHeader } from "@/components/panel/page-header";
import { NAME_MAX_LENGTH } from "@/features/request-flow/input";
import { EMAIL_MAX_LENGTH } from "@/lib/public-form/email";
import { cn } from "@/lib/utils";

import {
  type AgentError,
  type AgentField,
  type Answer,
  FIELD_OF,
  fill,
  newAgentIn,
  type Problem,
} from "./agents";
import { Handover } from "./handover";
import { ErrorLine, focusField, FormButtons, LOCKED } from "./parts";
import { PasswordField } from "./password-field";
import type { CreateAgentText } from "./text";
import { useSend } from "./use-send";

type CreateAction = (typed: FormData) => Promise<Answer<{ login: string }>>;

/** The API refuses what was typed itself: no try before can have made an agent with it. */
const SETTLES: readonly AgentError[] = ["too_short", "too_long", "not_accepted"];

/**
 * The page's heading and, in one place under it, the way to a new agent (#857): the form its
 * button opens, then the login and the password to hand over, once.
 */
export function CreateAgent({
  create,
  empty,
  text,
}: {
  create: CreateAction;
  /** What the page says of a team with no agent in it. */
  empty: ReactNode;
  text: CreateAgentText;
}) {
  const [open, setOpen] = useState(false);
  const [made, setMade] = useState(false);
  // No longer so once one was made here, before the list says it and even if it can't be read.
  const nobody = made ? null : empty;
  // The button takes the focus back once what it opened is gone.
  const [closed, setClosed] = useState(false);
  const close = () => {
    setOpen(false);
    setClosed(true);
  };

  return (
    <>
      <PageHeader
        title={text.title}
        description={text.description}
        actions={
          open ? null : (
            <Button
              type="button"
              variant="primary"
              autoFocus={closed}
              onClick={() => setOpen(true)}
            >
              {text.open}
            </Button>
          )
        }
      />
      {open ? (
        <NewAgent
          create={create}
          text={text}
          onCancel={close}
          onDone={() => {
            close();
            setMade(true);
          }}
        />
      ) : (
        nobody
      )}
    </>
  );
}

/**
 * The form, then what it made. The password is this component's and not the page's: what Done
 * takes off the screen has to leave the page's memory too, and React keeps what a component that
 * stays has held.
 */
function NewAgent({
  create,
  text,
  onCancel,
  onDone,
}: {
  create: CreateAction;
  text: CreateAgentText;
  onCancel: () => void;
  onDone: () => void;
}) {
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const [problems, setProblems] = useState<readonly Problem[]>([]);
  const [press, setPress] = useState(0); // the one `problems` answer
  const [made, setMade] = useState<{ login: string; password: string } | null>(null);
  const { pending, send } = useSend("create");
  // The agent may have been made, and only this form knows with which password (#887). It stays as
  // it was sent until an answer settles that. That the address has an account does not: it may be
  // this one, and what the page then says of the password below is true of the one that was sent.
  const [unsure, setUnsure] = useState(false);
  const locked = pending || unsure;
  const look = unsure ? LOCKED : undefined;
  const wrong = problems.map(({ error }) => FIELD_OF[error]);
  const first = wrong.find((field) => field !== undefined);

  useEffect(() => focusField(form.current, "first_name"), []);
  // Once the sentences are on screen, so the field is read out with its own.
  useEffect(() => {
    if (first !== undefined) focusField(form.current, first);
  }, [problems, first]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    // Sent from here and not as the form's `action`: React empties such a form after each answer.
    event.preventDefault();
    if (pending) return;
    setPress((count) => count + 1);
    const typed = new FormData(event.currentTarget);
    const language = event.currentTarget.elements.namedItem("locale");
    // A list that is `disabled`, as it is while the fields are locked, is left out of the form.
    if (language instanceof HTMLSelectElement) typed.set("locale", language.value);
    const agent = newAgentIn(typed);
    if (Array.isArray(agent)) {
      setProblems(agent.map((error) => ({ error, amount: null })));
      return;
    }
    setProblems([]);
    // The language is about to be `disabled`, which takes the focus off it. On a Mac, Return sends
    // the form from there; the button is where it can be sent again from.
    if (document.activeElement === language) {
      event.currentTarget.querySelector<HTMLElement>('[type="submit"]')?.focus();
    }
    send(typed, create, ({ done, problem }) => {
      if (problem === null) {
        setMade({ login: done.login, password: agent.temporary_password });
        return;
      }
      const { error } = problem;
      setUnsure(error === "unconfirmed" || (unsure && !SETTLES.includes(error)));
      setProblems([
        unsure && error === "email_taken" ? { ...problem, error: "maybe_made" } : problem,
      ]);
    });
  };

  if (made !== null) {
    return (
      <div className={PANEL}>
        <Handover
          title={text.made}
          login={made.login}
          password={made.password}
          lines={[text.share]}
          onDone={onDone}
          text={text.handover}
        />
      </div>
    );
  }

  const sentenceOf = (field: AgentField | undefined): string | null => {
    const found = problems[wrong.indexOf(field)];
    return found ? fill(text.errors[found.error], "", found.amount) : null;
  };
  /** A field's own problem: several can show, and the first, which takes the focus, is read out. */
  const about = (field: AgentField) => ({
    error: sentenceOf(field),
    press,
    quiet: field !== first,
  });
  const whole = sentenceOf(undefined);

  return (
    <form
      ref={form}
      method="post"
      autoComplete="off" // a shown password is a text field: see `PasswordField`
      onSubmit={submit}
      noValidate
      aria-labelledby={id}
      className={PANEL}
    >
      <h2 id={id} className="text-base font-semibold text-panel-ink">
        {text.open}
      </h2>
      <div className="grid gap-4 md:grid-cols-2">
        <Field
          name="first_name"
          label={text.firstName}
          maxLength={NAME_MAX_LENGTH}
          readOnly={locked}
          className={look}
          {...about("first_name")}
        />
        <Field
          name="last_name"
          label={text.lastName}
          maxLength={NAME_MAX_LENGTH}
          readOnly={locked}
          className={look}
          {...about("last_name")}
        />
        <Field
          name="email"
          label={text.email}
          type="email"
          inputMode="email"
          autoCapitalize="none"
          spellCheck={false}
          maxLength={EMAIL_MAX_LENGTH}
          readOnly={locked}
          className={look}
          help={text.emailHelp}
          {...about("email")}
        />
        <div className="flex flex-col gap-1">
          <Label htmlFor={`${id}-locale`}>{text.language}</Label>
          <Select
            id={`${id}-locale`}
            name="locale"
            defaultValue={text.languages[0]?.value}
            disabled={locked} // it has no `readOnly`, and what shows is what was sent
            className={look}
            aria-describedby={`${id}-locale-help`}
          >
            {text.languages.map(({ value, name }) => (
              <option key={value} value={value} lang={value}>
                {name}
              </option>
            ))}
          </Select>
          <p id={`${id}-locale-help`} className="text-sm text-panel-muted">
            {text.languageHelp}
          </p>
        </div>
      </div>
      <PasswordField
        pending={pending}
        locked={unsure}
        text={text.passwordField}
        {...about("temporary_password")}
      />
      {whole !== null ? <ErrorLine>{whole}</ErrorLine> : null}
      <FormButtons
        pending={pending}
        submit={text.submit}
        submitting={text.submitting}
        cancel={text.cancel}
        onCancel={onCancel}
      />
    </form>
  );
}

/** One line of the form, with what is wrong with it and what it is for tied to it. */
function Field({
  label,
  help = [],
  error,
  press,
  quiet,
  className,
  ...input
}: {
  name: AgentField;
  label: string;
  help?: readonly string[];
  error: string | null;
  /** The press it answers: the same sentence for the next one is put in again, to be heard. */
  press: number;
  quiet: boolean;
} & Omit<ComponentProps<"input">, "name">) {
  const id = useId();
  const described = [
    ...(error === null ? [] : [`${id}-error`]),
    ...help.map((_, line) => `${id}-help-${line}`),
  ];
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        required
        aria-invalid={error !== null ? true : undefined}
        aria-describedby={described.length > 0 ? described.join(" ") : undefined}
        className={cn("aria-invalid:border-panel-danger", className)}
        {...input}
      />
      {error !== null ? (
        <ErrorLine key={press} id={`${id}-error`} quiet={quiet}>
          {error}
        </ErrorLine>
      ) : null}
      {help.map((sentence, line) => (
        <p key={sentence} id={`${id}-help-${line}`} className="text-sm text-panel-muted">
          {sentence}
        </p>
      ))}
    </div>
  );
}
