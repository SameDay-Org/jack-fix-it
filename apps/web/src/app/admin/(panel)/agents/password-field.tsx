"use client";

import { Eye, EyeOff } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { Button } from "@/components/panel/button";
import { Input, Label } from "@/components/panel/field";
import { cn } from "@/lib/utils";

import { ErrorLine, LOCKED, SaidLine, useCopy } from "./parts";
import { generatePassword } from "./password";
import type { PasswordFieldText } from "./text";

/**
 * The temporary password an admin types or generates (#857). What is in it lives in the input and
 * nowhere else: React would write a controlled value into the markup. Hidden until its button,
 * Generate or a refused copy shows it, and again while it is being sent: a browser may keep what a
 * readable field held as a suggestion for the next person. It stays out of the spell checker (some
 * send what they check away) and of Edge's own eye, which would be a second one.
 *
 * Its form has to say `autoComplete="off"`: shown, it is a text field, and a browser writes those
 * in clear to a file of its profile, to restore the tab with.
 */
export function PasswordField({
  pending,
  locked = false,
  error: refused,
  press,
  quiet = false,
  text,
}: {
  pending: boolean;
  /** It stays as it is, though it is not under way: it can be shown and copied, and no more. */
  locked?: boolean;
  /** What the form's last press found wrong with it, and which press that was. */
  error: string | null;
  press: number;
  /** Another field's error is being read out (`ErrorLine`). */
  quiet?: boolean;
  text: PasswordFieldText;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [visible, setVisible] = useState(false);
  const [empty, setEmpty] = useState(true);
  const fixed = pending || locked;
  const sending = useRef(pending); // for a clipboard that answers later than it was asked
  useEffect(() => {
    sending.current = pending;
  }, [pending]);
  const { said, replaced, copy } = useCopy(text, () => {
    const field = input.current;
    if (!field || sending.current) return; // it stays hidden while it is being sent
    flushSync(() => setVisible(true)); // shown first: nothing can be copied from a hidden field
    field.focus(); // not every browser does it with the selection
    field.select();
  });
  const shown = visible && !pending;
  const Icon = shown ? EyeOff : Eye;
  // What Generate has written since is not what was refused.
  const [generatedAt, setGeneratedAt] = useState<number | null>(null);
  const error = generatedAt === press ? null : refused;

  const generate = () => {
    if (fixed || !input.current) return;
    input.current.value = generatePassword();
    setVisible(true);
    setEmpty(false);
    setGeneratedAt(press);
    replaced(text.generated);
  };

  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{text.label}</Label>
      <div className="flex flex-col gap-2 md:grid md:grid-cols-2 md:gap-4">
        <div className="flex flex-col gap-1">
          <div className="relative">
            <Input
              ref={input}
              id={id}
              name="temporary_password"
              type={shown ? "text" : "password"}
              autoComplete="new-password"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              required
              readOnly={fixed}
              onInput={(event) => {
                setEmpty(event.currentTarget.value === "");
                replaced("");
              }}
              aria-invalid={error !== null ? true : undefined}
              aria-describedby={error !== null ? `${id}-error` : undefined}
              className={cn(
                "pr-12 font-mono aria-invalid:border-panel-danger [&::-ms-reveal]:hidden",
                locked && LOCKED,
              )}
            />
            <button
              type="button"
              aria-label={text.show}
              aria-pressed={shown}
              aria-controls={id}
              aria-disabled={pending ? true : undefined}
              onClick={() => {
                if (!pending) setVisible((now) => !now);
              }}
              className="absolute inset-y-0 right-0 flex w-12 items-center justify-center rounded-sm text-panel-muted hover:text-panel-ink focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-panel-brand-ink"
            >
              <Icon aria-hidden className="size-5" />
            </button>
          </div>
          {error !== null ? (
            <ErrorLine key={press} id={`${id}-error`} quiet={quiet}>
              {error}
            </ErrorLine>
          ) : null}
        </div>
        <div className="flex flex-wrap items-start gap-2">
          <Button
            type="button"
            aria-disabled={fixed ? true : undefined}
            onClick={generate}
            className={fixed ? "cursor-default opacity-60" : undefined}
          >
            {text.generate}
          </Button>
          <Button
            type="button"
            aria-disabled={empty ? true : undefined}
            onClick={() => {
              if (input.current?.value) void copy(input.current.value);
            }}
            className={empty ? "cursor-default opacity-60" : undefined}
          >
            {text.copy}
          </Button>
        </div>
      </div>
      <SaidLine said={said} />
    </div>
  );
}
