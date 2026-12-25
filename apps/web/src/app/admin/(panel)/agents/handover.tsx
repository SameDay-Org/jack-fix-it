"use client";

import { useEffect, useId, useRef } from "react";

import { Button } from "@/components/panel/button";
import { cn } from "@/lib/utils";

import { OpenedTitle, SaidLine, useCopy, useReadAgain, WORDS } from "./parts";
import type { HandoverText } from "./text";

/**
 * What the admin hands to the agent, shown once (#857): the address to sign in with and the
 * temporary password, just set. The page keeps the password only while this is on screen; Done
 * takes both away. No other key or press closes it, since nothing can bring the password back.
 *
 * The list is read again when it goes, and not before: see `actions.ts`.
 */
export function Handover({
  title,
  login,
  password,
  lines,
  onDone,
  text,
}: {
  title: string;
  login: string;
  password: string;
  /** What to do with it, a sentence each. */
  lines: readonly string[];
  onDone: () => void;
  text: HandoverText;
}) {
  const id = useId();
  const shown = useRef<HTMLElement>(null);
  const readAgain = useReadAgain();
  // However it goes: after a link instead of Done, Back would bring the list as it was before.
  useEffect(() => readAgain, [readAgain]);
  const { said, copy } = useCopy(text, () => {
    if (shown.current) getSelection()?.selectAllChildren(shown.current);
  });

  return (
    <section aria-labelledby={id} className="flex flex-col gap-4">
      {/* Read with what to do, never with the password. */}
      <OpenedTitle id={id} describedBy={`${id}-lines`}>
        {title}
      </OpenedTitle>
      <dl className="flex flex-wrap gap-x-8 gap-y-3">
        <div className="flex min-w-0 flex-col gap-1">
          <dt className="text-xs text-panel-muted">{text.login}</dt>
          <dd className="text-sm wrap-anywhere text-panel-ink">{login}</dd>
        </div>
        <div className="flex min-w-0 flex-col gap-1">
          <dt className="text-xs text-panel-muted">{text.password}</dt>
          <dd>
            {/* Every space as it was typed: it is part of the password. And never sent to a
                translator with the rest of the page. */}
            <code
              ref={shown}
              translate="no"
              className="font-mono text-lg font-semibold wrap-anywhere whitespace-pre-wrap text-panel-ink select-all"
            >
              {password}
            </code>
          </dd>
        </div>
      </dl>
      {/* Read out when it changes: the password may stop working while it is on screen. */}
      <div
        id={`${id}-lines`}
        aria-live="polite"
        className={cn(WORDS, "flex max-w-prose flex-col gap-1")}
      >
        {[text.once, ...lines].map((line) => (
          <p key={line}>{line}</p>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="primary" onClick={() => void copy(password)}>
            {text.copy}
          </Button>
          <Button type="button" onClick={onDone}>
            {text.done}
          </Button>
        </div>
        <SaidLine said={said} />
      </div>
    </section>
  );
}
