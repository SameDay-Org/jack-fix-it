"use client";

import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";

import { Badge, type BadgeTone } from "@/components/panel/badge";
import { Button } from "@/components/panel/button";
import { ListFact } from "@/components/panel/work-list";
import { cn } from "@/lib/utils";

import { type AgentError, type Answer, fill, type PasswordShown, type Person } from "./agents";
import { FACT_BADGE, FACTS, LINE, MANAGE, NAMED, WHO } from "./frame";
import { ErrorLine, takeFocus } from "./parts";
import { PasswordStep, ReactivatedStep, StatusStep } from "./steps";
import type { AgentRowText } from "./text";
import { useSend } from "./use-send";

type AgentAction = (agentId: string, form: FormData) => Promise<Answer<true>>;
export type AgentActions = {
  setPassword: AgentAction;
  deactivate: AgentAction;
  reactivate: AgentAction;
};

/** How a password that is not simply theirs reads: under way, or waiting for an admin. */
const PASSWORD_TONE: Record<Exclude<PasswordShown, "own">, BadgeTone> = {
  temporary: "info",
  temporary_expired: "warning",
  invite_pending: "info",
  invite_expired: "warning",
  none: "warning",
};

/**
 * What is open under someone's line, one thing at a time: what may be done, then the step that was
 * chosen, then what it leads to: a new password to hand over (`given`), or the question that comes
 * after a reactivation (`already`: the account was active before the press, maybe thanks to an
 * earlier one whose answer was lost).
 */
type Open =
  "actions" | "password" | "given" | "deactivate" | "reactivate" | "reactivated" | "already";

/**
 * One person of the team's list (#857): who they are, their facts, and for an agent one button that
 * opens what an admin may do. Each step says what it does and asks again. The button, Cancel or
 * Escape closes it, and the focus goes back to the button.
 *
 * A reactivation brings the agent's old password back (#725), so the row asks for a new one at
 * once. While a new password is on screen no press or key here but its own Done takes it away.
 */
export function AgentRow({
  person: read,
  actions,
  text,
}: {
  /** As the list was last read. */
  person: Person;
  actions: AgentActions;
  text: AgentRowText;
}) {
  const id = useId();
  // With what the API has answered since. The row says it at once, and goes on saying it when the
  // list cannot be read again; the next one that is read has the last word.
  const [since, setSince] = useState({ read, person: read });
  const person = since.read === read ? since.person : read;
  const { name, email, role, own, active, manageable } = person;
  const learn = (facts: Partial<Pick<Person, "active" | "password">>) =>
    setSince({ read, person: { ...person, ...facts } });

  const [open, setOpen] = useState<Open | null>(null);
  const given = open === "given";
  // Whatever a list says that was read before this one was set, and drawn after.
  const password = given ? "temporary" : person.password;
  // What the last step came to, once it is gone: what was asked, or why not.
  const [done, setDone] = useState("");
  const [refusal, setRefusal] = useState("");
  const { pending, send } = useSend(open ?? "");
  const button = useRef<HTMLButtonElement>(null);
  const alert = useRef<HTMLParagraphElement>(null);

  const show = (next: Open | null) => {
    setDone("");
    setRefusal("");
    setOpen(next);
  };
  const close = () => {
    if (!pending) show(null);
  };
  const over = (error: AgentError) => {
    if (error === "already_active") {
      learn({ active: true });
      show("already");
      return;
    }
    if (error === "already_inactive") learn({ active: false });
    show(null);
    setRefusal(fill(text.errors[error], name));
  };

  // What closed gives the focus to why, when it was refused, or else back to the button.
  const was = useRef<Open | null>(null);
  useEffect(() => {
    if (was.current !== null && open === null) takeFocus(alert.current ?? button.current);
    was.current = open;
  }, [open]);

  return (
    <div
      onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
        if (event.key !== "Escape" || open === null || given) return;
        event.preventDefault();
        close();
      }}
    >
      <div className={LINE}>
        <div className={WHO}>
          <p className={cn(NAMED, "text-sm font-semibold text-panel-ink")}>
            <span className="min-w-0 wrap-anywhere">{name}</span>
            {own ? <Badge>{text.you}</Badge> : null}
          </p>
          <p className="text-xs wrap-anywhere text-panel-muted">
            <span className="sr-only">{text.columns.email}: </span>
            {email}
          </p>
        </div>
        {/* A badge only where something is off or under way: a team that is well shows none. */}
        <div data-part="facts" className={cn(FACTS, "text-panel-ink")}>
          <ListFact label={text.columns.role}>{text.roles[role]}</ListFact>
          <ListFact label={text.columns.status}>
            {active ? text.status.active : <Badge className={FACT_BADGE}>{text.status.off}</Badge>}
          </ListFact>
          <ListFact label={text.columns.password}>
            {active && password !== "own" ? (
              <Badge tone={PASSWORD_TONE[password]} className={FACT_BADGE}>
                {text.passwords[password]}
              </Badge>
            ) : (
              text.passwords[password]
            )}
          </ListFact>
        </div>
        {manageable && !given ? (
          <div data-part="manage" className={MANAGE}>
            <Button
              ref={button}
              type="button"
              aria-expanded={open !== null}
              aria-controls={open !== null ? id : undefined}
              aria-disabled={pending ? true : undefined}
              onClick={() => (open === null ? show("actions") : close())}
              className={open !== null ? "border-panel-ink bg-panel-sunken" : undefined}
            >
              {text.manage}
              <span className="sr-only">: {name}</span>
            </Button>
          </div>
        ) : null}
      </div>
      {manageable && open !== null ? (
        <div id={id} data-part="open" className="mt-3 border-t border-panel-line pt-4">
          {open === "actions" ? (
            <div role="group" aria-label={name} className="flex flex-wrap gap-2">
              <Button type="button" onClick={() => show("password")}>
                {text.setPassword.action}
              </Button>
              <Button type="button" onClick={() => show(active ? "deactivate" : "reactivate")}>
                {active ? text.deactivate.action : text.reactivate.action}
              </Button>
            </div>
          ) : open === "password" || given ? (
            <PasswordStep
              person={person}
              action={actions.setPassword}
              pending={pending}
              send={send}
              onGiven={() => show("given")}
              onDone={() => {
                learn({ password: "temporary" });
                show(null);
              }}
              onOver={over}
              onCancel={close}
              text={text}
            />
          ) : open === "deactivate" || open === "reactivate" ? (
            <StatusStep
              person={person}
              to={open}
              action={actions[open]}
              pending={pending}
              send={send}
              onDone={() => {
                learn({ active: open === "reactivate" });
                show(open === "reactivate" ? "reactivated" : null);
                if (open === "deactivate") setDone(fill(text.deactivate.done, name));
              }}
              onOver={over}
              onCancel={close}
              text={text}
            />
          ) : (
            <ReactivatedStep
              person={person}
              already={open === "already"}
              onSetPassword={() => show("password")}
              onLater={close}
              text={text}
            />
          )}
        </div>
      ) : null}
      {/* Always there, so what it says is announced; to the eye, the row's own badge says it. */}
      <p role="status" className="sr-only">
        {done}
      </p>
      {refusal !== "" ? (
        <ErrorLine ref={alert} tabIndex={-1} className="mt-3">
          {refusal}
        </ErrorLine>
      ) : null}
    </div>
  );
}
