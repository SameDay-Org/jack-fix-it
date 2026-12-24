"use client";

import { type ReactNode, useState, useTransition } from "react";

import { buttonClass } from "@/components/panel/button";
import { ErrorState } from "@/components/panel/error-state";
import { cn } from "@/lib/utils";

import { AGENTS_PATH } from "./agents";
import { useReadAgain } from "./parts";

/**
 * The team's list as it was last read. When the list alone can't be read again, the one on screen
 * stays, with the reason above it, and what is open in a row with it: a step half filled in, a
 * password just set and not yet handed over. The retry reads it in place for the same reason, and
 * as a link it works before the script does. (An API that can't even say who is signed in gives the
 * panel's error screen in place of the whole page.)
 */
export function KeptList({
  list,
  text,
}: {
  /** null: it could not be read. */
  list: ReactNode;
  text: { error: string; retry: string };
}) {
  const readAgain = useReadAgain();
  const [retrying, startTransition] = useTransition();
  const [last, setLast] = useState(list);
  if (list !== null && list !== last) setLast(list);

  return (
    <>
      {list === null ? (
        <ErrorState
          title={text.error}
          action={
            <a
              href={AGENTS_PATH}
              onClick={(event) => {
                event.preventDefault();
                if (!retrying) startTransition(readAgain);
              }}
              className={cn(buttonClass(), retrying && "cursor-default opacity-60")}
            >
              {text.retry}
            </a>
          }
        />
      ) : null}
      {list ?? last}
    </>
  );
}
