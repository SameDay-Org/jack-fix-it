"use client";

import {
  type FormEvent,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  useTransition,
} from "react";

import { FOCUS_ON_LIGHT, PRIMARY_ACTION } from "@/features/site/ui";
import type { Locale } from "@/i18n/config";

import {
  checkFields,
  EMAIL_MAX_LENGTH,
  MESSAGE_MAX_LENGTH,
  NAME_MAX_LENGTH,
  SUPPORT_TOPICS,
} from "./fields";
import type {
  SupportError,
  SupportField,
  SupportFormText,
  SupportInput,
  SupportResult,
} from "./types";

// Plain class strings: a client component on a public page does not import `cn` (it would ship
// tailwind-merge; apps/web/AGENTS.md).
const LABEL = "text-base font-bold text-navy-900";
const FIELD = `block w-full rounded-md border-2 border-gray-500 bg-white px-4 text-base text-navy-900 aria-invalid:border-danger ${FOCUS_ON_LIGHT}`;
const FIELD_ERROR = "text-sm font-semibold text-danger";

type SupportFormProps = {
  locale: Locale;
  text: SupportFormText;
  send: (input: SupportInput) => Promise<SupportResult>;
};

const EMPTY = { name: "", email: "", topic: "", message: "" };

const NO_SUBSCRIPTION = () => () => {};

/**
 * False in the server's HTML, true once the form runs in the browser. Until then Send stays
 * disabled: the browser would post the bare form and the message would be lost (Vault on #742).
 */
function useRunning(): boolean {
  return useSyncExternalStore(
    NO_SUBSCRIPTION,
    () => true,
    () => false,
  );
}

/**
 * The support form (#644): name, email, topic and message, sent to the team. Fields that are
 * not right are named, and the first takes the focus; a refusal keeps what was typed and says
 * what to do; the button sends once while it waits. Once sent, the form clears and one line
 * says so, taking the focus. The hidden field is a trap for scripts. Nothing typed is ever
 * shown back except in its own field. The form posts (never a GET, which would put what was
 * typed in the address), and only once its script runs; without the script it says so.
 */
export function SupportForm({ locale, text, send }: SupportFormProps) {
  const [values, setValues] = useState(EMPTY);
  const [website, setWebsite] = useState("");
  const [invalid, setInvalid] = useState<SupportField[]>([]);
  const [error, setError] = useState<SupportError | null>(null);
  const [sent, setSent] = useState(false);
  const [pending, startTransition] = useTransition();
  const running = useRunning();
  const fields = useRef<Partial<Record<SupportField, HTMLElement | null>>>({});
  const done = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    if (sent) done.current?.focus();
  }, [sent]);

  function set(field: SupportField, value: string) {
    setValues((current) => ({ ...current, [field]: value }));
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    setSent(false);
    const check = checkFields(values);
    if (!check.ok) {
      setInvalid(check.invalid);
      setError(null);
      fields.current[check.invalid[0] ?? "name"]?.focus();
      return;
    }
    setInvalid([]);
    setError(null);
    startTransition(async () => {
      let result: SupportResult;
      try {
        result = await send({ ...values, website, locale });
      } catch {
        result = { kind: "error", error: "unavailable" };
      }
      if (result.kind === "error") return setError(result.error);
      setValues(EMPTY);
      setWebsite("");
      setSent(true);
    });
  }

  /** A field's own error id, when it is not right. */
  const errorId = (field: SupportField) =>
    invalid.includes(field) ? `support-${field}-error` : undefined;
  const describe = (field: SupportField, ...ids: (string | undefined)[]) =>
    [...ids, errorId(field)].filter(Boolean).join(" ") || undefined;
  const fieldError = (field: SupportField) =>
    invalid.includes(field) ? (
      <p id={`support-${field}-error`} className={FIELD_ERROR}>
        {text.fieldErrors[field]}
      </p>
    ) : null;

  return (
    <form
      method="post"
      noValidate
      onSubmit={submit}
      aria-labelledby="support-form-title"
      className="relative mt-4 flex w-full flex-col gap-3 rounded-lg bg-white p-6 text-left shadow-xl shadow-navy-900/10"
    >
      <h2 id="support-form-title" className="text-2xl font-extrabold text-navy-900">
        {text.title}
      </h2>

      <label htmlFor="support-name" className={`mt-2 ${LABEL}`}>
        {text.name}
      </label>
      <input
        ref={(node) => {
          fields.current.name = node;
        }}
        id="support-name"
        name="name"
        type="text"
        autoComplete="name"
        maxLength={NAME_MAX_LENGTH}
        value={values.name}
        aria-invalid={invalid.includes("name") || undefined}
        aria-describedby={describe("name")}
        className={`h-12 ${FIELD}`}
        onChange={(event) => set("name", event.target.value)}
      />
      {fieldError("name")}

      <label htmlFor="support-email" className={`mt-2 ${LABEL}`}>
        {text.email}
      </label>
      <input
        ref={(node) => {
          fields.current.email = node;
        }}
        id="support-email"
        name="email"
        type="email"
        autoComplete="email"
        maxLength={EMAIL_MAX_LENGTH}
        value={values.email}
        aria-invalid={invalid.includes("email") || undefined}
        aria-describedby={describe("email")}
        className={`h-12 ${FIELD}`}
        onChange={(event) => set("email", event.target.value)}
      />
      {fieldError("email")}

      <label htmlFor="support-topic" className={`mt-2 ${LABEL}`}>
        {text.topic}
      </label>
      <select
        ref={(node) => {
          fields.current.topic = node;
        }}
        id="support-topic"
        name="topic"
        value={values.topic}
        aria-invalid={invalid.includes("topic") || undefined}
        aria-describedby={describe("topic")}
        className={`h-12 ${FIELD}`}
        onChange={(event) => set("topic", event.target.value)}
      >
        <option value="" disabled>
          {text.topicPlaceholder}
        </option>
        {SUPPORT_TOPICS.map((topic) => (
          <option key={topic} value={topic}>
            {text.topics[topic]}
          </option>
        ))}
      </select>
      {fieldError("topic")}

      <label htmlFor="support-message" className={`mt-2 ${LABEL}`}>
        {text.message}
      </label>
      <textarea
        ref={(node) => {
          fields.current.message = node;
        }}
        id="support-message"
        name="message"
        rows={6}
        maxLength={MESSAGE_MAX_LENGTH}
        value={values.message}
        aria-invalid={invalid.includes("message") || undefined}
        aria-describedby={describe("message", "support-message-hint")}
        className={`py-3 ${FIELD}`}
        onChange={(event) => set("message", event.target.value)}
      />
      <p id="support-message-hint" className="text-sm text-gray-500">
        {text.messageHint}
      </p>
      {fieldError("message")}

      {/* Only a script fills this: off screen, out of the tab order, hidden from readers, and
          out of autofill, so a person's message is never dropped (Vault on #709). */}
      <div aria-hidden="true" className="absolute -left-[9999px] h-px w-px overflow-hidden">
        <label htmlFor="support-website">{text.honeypot}</label>
        <input
          id="support-website"
          name="website"
          type="text"
          tabIndex={-1}
          autoComplete="off"
          value={website}
          onChange={(event) => setWebsite(event.target.value)}
        />
      </div>

      <noscript>
        <p className={FIELD_ERROR}>{text.noScript}</p>
      </noscript>
      <button
        type="submit"
        disabled={!running}
        aria-disabled={pending || undefined}
        className={`${PRIMARY_ACTION} ${FOCUS_ON_LIGHT} mt-3 self-start`}
      >
        {text.submit}
      </button>
      {error ? (
        <p role="alert" className={FIELD_ERROR}>
          {text.errors[error]}
        </p>
      ) : null}
      <p role="status" className="text-sm text-gray-500">
        {pending ? text.sending : ""}
      </p>
      {sent ? (
        <p
          ref={done}
          tabIndex={-1}
          role="status"
          className="rounded-md bg-gray-50 px-4 py-3 text-base font-semibold text-navy-900 outline-none"
        >
          {text.sent}
        </p>
      ) : null}
    </form>
  );
}
