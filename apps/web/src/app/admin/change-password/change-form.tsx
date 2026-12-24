"use client";

import { Eye, EyeOff } from "lucide-react";
import { unstable_rethrow } from "next/navigation";
import {
  type FormEvent,
  type Ref,
  useActionState,
  useEffect,
  useRef,
  useState,
  useTransition,
} from "react";

import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { useRunning } from "@/lib/public-form/running";

import {
  AMOUNT,
  type ChangeError,
  type ChangeState,
  emptiedBy,
  FIELD_OF,
  NOTHING_SAID,
  PASSWORD_FIELDS,
  type PasswordField,
  problemWith,
} from "./change";

export type ChangeFormText = {
  /** `show` names the button that shows what is typed in that field. */
  fields: Record<PasswordField, { label: string; show: string }>;
  submit: string;
  submitting: string;
  /** A sentence with a number has `AMOUNT` where it goes. */
  errors: Record<ChangeError, string>;
};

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
 * away), shows its sentence under the field it is about and puts the focus in that field. So
 * does a request that never came back: trying again is safe, since a change that did go through
 * ended this session, and the next try ends at the sign-in.
 *
 * It works without JavaScript: then the browser posts it, never as a GET, and the page comes
 * back with the sentence and empty fields.
 */
export function ChangeForm({
  action,
  email,
  text,
}: {
  action: (previous: ChangeState, form: FormData) => Promise<ChangeState>;
  /** Whose password it is, for the browser's password manager. */
  email: string;
  text: ChangeFormText;
}) {
  // What the server answered a post made without the script, written into this page.
  const [posted, post] = useActionState(action, NOTHING_SAID);
  const [said, setSaid] = useState(posted);
  const [visible, setVisible] = useState<readonly PasswordField[]>([]);
  const [pending, startTransition] = useTransition();
  const running = useRunning();
  const inputs = useRef<Partial<Record<PasswordField, HTMLInputElement | null>>>({});

  // Once the sentence is on screen, so the field is read out with it.
  useEffect(() => {
    const field = said.error === null ? null : FIELD_OF[said.error];
    if (field !== null) inputs.current[field]?.focus();
  }, [said]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    // Sent from here and not by React, which empties a form it sent after every answer.
    event.preventDefault();
    if (pending) return;
    const form = new FormData(event.currentTarget);
    const problem = problemWith(form);
    if (problem !== null) {
      setSaid({ error: problem, amount: null });
      return;
    }
    setSaid(NOTHING_SAID);
    // Hidden again before it leaves: a browser may keep what a readable field held as a
    // suggestion for the next person.
    setVisible([]);
    startTransition(async () => {
      let answer: ChangeState;
      try {
        answer = await action(NOTHING_SAID, form);
      } catch (failure) {
        unstable_rethrow(failure); // the answer is another page: the panel, or the sign-in
        answer = { error: "unavailable", amount: null };
      }
      for (const name of answer.error === null ? [] : emptiedBy(answer.error)) {
        const input = inputs.current[name];
        if (input) input.value = "";
      }
      setSaid(answer);
    });
  };

  const sentence =
    said.error === null ? null : text.errors[said.error].replace(AMOUNT, String(said.amount));
  const about = said.error === null ? null : FIELD_OF[said.error];

  return (
    // Until the script runs the browser itself asks for an empty field (`required`).
    <form action={post} onSubmit={submit} noValidate={running} className="flex flex-col gap-4">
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
 * not (`aria-pressed`); it is drawn once the script runs, in room the field always leaves, so
 * nothing moves and there is never a dead button. The field stays out of the spell checker
 * (some send what they check away) and of Edge's own eye, which would be a second one.
 */
function PasswordInput({
  ref,
  name,
  label,
  showLabel,
  visible,
  onToggle,
  error,
}: {
  ref: Ref<HTMLInputElement>;
  name: PasswordField;
  label: string;
  showLabel: string;
  visible: boolean;
  onToggle: () => void;
  error: string | null;
}) {
  const running = useRunning();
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
        {running ? (
          <button
            type="button"
            aria-label={showLabel}
            aria-pressed={visible}
            aria-controls={name}
            onClick={onToggle}
            className="absolute inset-y-0 right-0 flex w-11 items-center justify-center rounded-pill text-gray-500 outline-none hover:text-navy-900 focus-visible:ring-2 focus-visible:ring-green-700 focus-visible:ring-inset"
          >
            <Icon aria-hidden className="size-5" />
          </button>
        ) : null}
      </div>
      {error !== null ? <ErrorLine id={`${name}-error`}>{error}</ErrorLine> : null}
    </div>
  );
}
