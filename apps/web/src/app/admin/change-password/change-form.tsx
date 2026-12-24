"use client";

import { Eye, EyeOff } from "lucide-react";
import { unstable_isUnrecognizedActionError, unstable_rethrow } from "next/navigation";
import { type FormEvent, type Ref, useEffect, useRef, useState, useTransition } from "react";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { useRunning } from "@/lib/public-form/running";

import {
  AMOUNT,
  type ChangeError,
  emptiedBy,
  FIELD_OF,
  PASSWORD_FIELDS,
  type PasswordField,
  problemWith,
  type Refusal,
} from "./change";

export type ChangeFormText = {
  /** `show` names the button that shows what is typed in that field. */
  fields: Record<PasswordField, { label: string; show: string }>;
  submit: string;
  submitting: string;
  /** A sentence with a number has `AMOUNT` where it goes. */
  errors: Record<ChangeError, string>;
};

const UNCONFIRMED: Refusal = { error: "unconfirmed", amount: null };

/**
 * One press at a time in the whole browser, in the order they came (#887). Its tabs share one
 * session, which a change ends, and its answer brings the new one. A press that left meanwhile
 * would still carry the old one: told that the password is wrong, or signing the browser out. One
 * that waits carries the new one, for an account with nothing left to change, and goes to the panel.
 *
 * Every browser that Next supports has these locks on a page that came by HTTPS, or from this
 * machine. Any other page has none, and sends at once.
 */
function inTurn<Answer>(send: () => Promise<Answer>): Promise<Answer> {
  return navigator.locks ? navigator.locks.request("jfi-change-password", send) : send();
}

const AUTOCOMPLETE: Record<PasswordField, string> = {
  current_password: "current-password",
  new_password: "new-password",
  repeat_password: "new-password",
};

/**
 * The form that puts the staff member's own password in place of a temporary one (#857).
 *
 * What is typed lives in the inputs and nowhere else: not in React's state, not in the markup,
 * and the action never sends it back. A refusal keeps it there (`emptiedBy` says what it takes
 * away), shows its sentence under the field it is about and puts the focus in that field.
 *
 * So does a request that never came back. Its change may have gone through, and the form says so
 * until the API answers another try. Trying again is safe: a change that went through ended this
 * session, so that try ends at the sign-in, which says so.
 *
 * It posts, never a GET, and its presses wait for the script (#750). A form the browser posts by
 * itself would get nowhere: Next would only draw the page again, with what was typed gone.
 *
 * `autoComplete="off"` is for a password that is shown: that makes it a text field, and a browser
 * writes those in clear to a file of its profile, to restore the tab with. Each field still says
 * what it is to the password manager.
 */
export function ChangeForm({
  action,
  email,
  text,
}: {
  action: (form: FormData) => Promise<Refusal>;
  /** Whose password it is, for the browser's password manager. */
  email: string;
  text: ChangeFormText;
}) {
  const [said, setSaid] = useState<Refusal | null>(null);
  const [visible, setVisible] = useState<readonly PasswordField[]>([]);
  const [pending, startTransition] = useTransition();
  const running = useRunning();
  const inputs = useRef<Partial<Record<PasswordField, HTMLInputElement | null>>>({});
  /** An earlier try may have been saved, and the API has answered none since. */
  const unsure = useRef(false);

  // Once the sentence is on screen, so the field is read out with it.
  useEffect(() => {
    const field = said === null ? null : FIELD_OF[said.error];
    if (field !== null) inputs.current[field]?.focus();
  }, [said]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    // Sent from here and not as the form's `action`: React empties such a form after each answer.
    event.preventDefault();
    if (pending) return;
    const form = new FormData(event.currentTarget);
    const problem = problemWith(form);
    setSaid(problem === null ? null : { error: problem, amount: null });
    if (problem !== null) return;
    // Hidden again before it leaves: a browser may keep what a readable field held as a
    // suggestion for the next person.
    setVisible([]);
    startTransition(async () => {
      let refusal: Refusal;
      try {
        refusal = await inTurn(() => action(form));
      } catch (failure) {
        unstable_rethrow(failure); // the answer is another page: the panel, or the sign-in
        // The page is older than the deploy that answers, which does not know its action: no try
        // from here can work, and the error screen's reads the page again.
        if (unstable_isUnrecognizedActionError(failure)) throw failure;
        refusal = UNCONFIRMED;
      }
      // True of this try, but not of the one before it.
      if (unsure.current && refusal.error === "unavailable") refusal = UNCONFIRMED;
      unsure.current = refusal.error === "unconfirmed";
      for (const name of emptiedBy(refusal.error)) {
        const input = inputs.current[name];
        if (input) input.value = "";
      }
      setSaid(refusal);
    });
  };

  const sentence =
    said === null ? null : text.errors[said.error].replace(AMOUNT, String(said.amount));
  const about = said === null ? null : FIELD_OF[said.error];

  return (
    <form
      method="post"
      autoComplete="off"
      onSubmit={submit}
      noValidate
      className="flex flex-col gap-4"
    >
      {/* No name: for the password manager only, never sent. */}
      <input type="text" autoComplete="username" defaultValue={email} readOnly hidden />
      {PASSWORD_FIELDS.map((name) => (
        <PasswordInput
          key={name}
          ref={(input) => {
            inputs.current[name] = input;
          }}
          name={name}
          label={text.fields[name].label}
          showLabel={text.fields[name].show}
          running={running}
          visible={visible.includes(name)}
          onToggle={() =>
            setVisible((now) =>
              now.includes(name) ? now.filter((other) => other !== name) : [...now, name],
            )
          }
          error={about === name ? sentence : null}
        />
      ))}
      {sentence !== null && about === null ? <ErrorLine>{sentence}</ErrorLine> : null}
      <Button
        type="submit"
        disabled={!running}
        aria-disabled={pending ? true : undefined}
        className={pending ? "mt-2 w-full cursor-default opacity-60" : "mt-2 w-full"}
      >
        {pending ? text.submitting : text.submit}
      </Button>
      {/* Always there, empty while there is nothing to say, so what it says is announced. */}
      <p role="status" className="sr-only">
        {pending ? text.submitting : ""}
      </p>
    </form>
  );
}

function ErrorLine({ id, children }: { id?: string; children: string }) {
  return (
    <p id={id} role="alert" className="text-sm font-semibold text-danger">
      {children}
    </p>
  );
}

/**
 * One password, hidden until its button shows it. The button keeps one name and says pressed or
 * not (`aria-pressed`). The field stays out of the spell checker (some send what they check
 * away) and of Edge's own eye, which would be a second one.
 */
function PasswordInput({
  ref,
  name,
  label,
  showLabel,
  running,
  visible,
  onToggle,
  error,
}: {
  ref: Ref<HTMLInputElement>;
  name: PasswordField;
  label: string;
  showLabel: string;
  running: boolean;
  visible: boolean;
  onToggle: () => void;
  error: string | null;
}) {
  const Icon = visible ? EyeOff : Eye;
  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={name}>{label}</Label>
      <div className="relative">
        <Input
          ref={ref}
          id={name}
          name={name}
          type={visible ? "text" : "password"}
          autoComplete={AUTOCOMPLETE[name]}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          required
          aria-invalid={error !== null ? true : undefined}
          aria-describedby={error !== null ? `${name}-error` : undefined}
          className="pr-12 [&::-ms-reveal]:hidden"
        />
        <button
          type="button"
          disabled={!running}
          aria-label={showLabel}
          aria-pressed={visible}
          aria-controls={name}
          onClick={onToggle}
          className="absolute inset-y-0 right-0 flex w-11 items-center justify-center rounded-pill text-gray-500 outline-none hover:text-navy-900 focus-visible:ring-2 focus-visible:ring-green-700 focus-visible:ring-inset"
        >
          <Icon aria-hidden className="size-5" />
        </button>
      </div>
      {error !== null ? <ErrorLine id={`${name}-error`}>{error}</ErrorLine> : null}
    </div>
  );
}
