"use client";

import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";

import { Badge, type BadgeTone } from "@/components/panel/badge";
import { Button } from "@/components/panel/button";
import { ListFact } from "@/components/panel/work-list";
import { cn } from "@/lib/utils";

import { type AgentError, type Answer, fill, type PasswordShown, type Person } from "./agents";
import { keepDoubts, useDoubts } from "./doubts";
import { FACT_BADGE, FACTS, LINE, MANAGE, NAMED, WHO } from "./frame";
import { knowMark, markRequests } from "./mark";
import { ErrorLine, takeFocus } from "./parts";
import { PermissionSwitches, type SetPermission } from "./permission-switches";
import { AlreadyActiveStep, DeactivateStep, PasswordStep } from "./steps";
import type { AgentRowText } from "./text";
import { useSend } from "./use-send";

type AgentAction = (agentId: string, form: FormData) => Promise<Answer<true>>;
export type AgentActions = {
  setPassword: AgentAction;
  setPermission: SetPermission;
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
 * chosen, then what it leads to: a new password to hand over (`given`, or `reactivated` with the
 * account on again), or the question that comes when the account was on before the press
 * (`already`).
 */
type Open =
  "actions" | "password" | "given" | "deactivate" | "reactivate" | "reactivated" | "already";

/** What an answer of the API says of an account. */
type Facts = Partial<Pick<Person, "active" | "password" | "permissions">>;

/**
 * One person of the team's list (#857): who they are, their facts, and for an agent one button that
 * opens what an admin may do. Each step says what it does and asks again. The button, Cancel or
 * Escape closes it, and the focus goes back to the button.
 *
 * All there is to do for an account that is off is to turn it on, with a new password (#885). While
 * a new password is on screen no press or key here but its own Done takes it away.
 */
export function AgentRow({
  person: read,
  readAt,
  mark,
  actions,
  text,
}: {
  /** As the list was last read. */
  person: Person;
  /** When that was, by the clock of `Answer.at`: the list has all that was done before it. */
  readAt: number;
  /** The mark that the list's request carried (`mark.ts`). */
  mark: number;
  actions: AgentActions;
  text: AgentRowText;
}) {
  const id = useId();
  useEffect(() => knowMark(mark), [mark]);
  // What the API has answered to a press here. The row says it at once, and goes on saying it until
  // a list that was read after it: one that was read before can be drawn later, since another row's
  // answer brings it. The newest has the last word whatever is open, and a password on screen is no
  // exception: someone else may have turned the account off, or the agent chosen their own.
  const [answers, setAnswers] = useState<readonly { at: number; facts: Facts }[]>([]);
  const person = answers.reduce<Person>(
    (known, { at, facts }) => (at > readAt ? { ...known, ...facts } : known),
    read,
  );
  const { name, email, role, own, manageable, active, password, permissions } = person;
  const learn = (facts: Facts, at: number) => setAnswers((before) => [...before, { at, facts }]);

  const [open, setOpen] = useState<Open | null>(null);
  const given = open === "given" || open === "reactivated";
  /** Which of the two that set a password. */
  const setting = open === "reactivate" || open === "reactivated" ? "reactivate" : "setPassword";
  // What the last step came to, once it is gone: what was asked, or why not.
  const [done, setDone] = useState("");
  const [refusal, setRefusal] = useState("");
  const { pending, send, doubt } = useSend(open ?? "");
  /** The permissions being changed: like a step's, their answers need the row open. */
  const [out, setOut] = useState(0);
  const busy = pending || out > 0;
  /**
   * The changes that may have been made. Each is told under its switch, however often the row is
   * closed and opened, until the permission is as was asked, its next try goes through, or, once
   * the row was closed over it, the list is one that was asked for after it. None is forgotten for
   * that: with an older list on the page again, it is in doubt again.
   */
  const inDoubt = useDoubts(read.id).filter(
    ({ permission, asked, since, closed }) =>
      permissions.includes(permission) !== asked && !((closed || open === null) && mark >= since),
  );
  const button = useRef<HTMLButtonElement>(null);
  const alert = useRef<HTMLParagraphElement>(null);

  const show = (next: Open | null) => {
    setDone("");
    setRefusal("");
    setOpen(next);
    if (open === null || next === null) {
      keepDoubts(read.id, (all) => all.map((one) => ({ ...one, closed: true })));
    }
    // Closed with no network, or back on the page: the list is still to be read again.
    if (inDoubt.length > 0) doubt();
  };
  const close = () => {
    if (!busy) show(null);
  };
  const over = (error: AgentError, at: number) => {
    if (error === "already_active") {
      learn({ active: true }, at);
      show("already");
      return;
    }
    if (error === "already_inactive") learn({ active: false }, at);
    show(null);
    setRefusal(fill(text.errors[error], name));
  };
  // It was on already when it was to be turned on, and someone has turned it off since: there is no
  // password to set any more, only an account to turn on.
  if (open === "already" && !active) {
    setOpen(null);
    setDone(fill(text.deactivate.done, name));
  }

  const step = (next: Open, label: string) => (
    <Button
      type="button"
      aria-disabled={busy ? true : undefined}
      onClick={() => {
        if (!busy) show(next);
      }}
    >
      {label}
    </Button>
  );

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
          <p data-part="granted" className="text-xs text-panel-muted">
            {role === "admin"
              ? text.permissions.all
              : permissions.length === 0
                ? text.permissions.none
                : fill(text.permissions.some, name, permissions.length)}
          </p>
          {/* The number may be wrong: said here while the switch that says so is not on the page. */}
          {manageable && inDoubt.length > 0 && open !== "actions" ? (
            <ErrorLine quiet data-part="doubt" className="text-xs">
              {fill(text.errors.unconfirmed, name)}
            </ErrorLine>
          ) : null}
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
              aria-disabled={busy ? true : undefined}
              onClick={() => (open === null ? show("actions") : close())}
              className={open !== null ? "border-panel-ink bg-panel-sunken" : undefined}
            >
              {text.manage}
              <span className="sr-only">: {name}</span>
            </Button>
          </div>
        ) : null}
      </div>
      {/* Whatever their role is by now, a password that is on its way is shown, until Done. */}
      {(manageable || pending || given) && open !== null ? (
        <div id={id} data-part="open" className="mt-3 border-t border-panel-line pt-4">
          {open === "actions" ? (
            <div className="flex flex-col gap-4">
              <div role="group" aria-label={name} className="flex flex-wrap gap-2">
                {active ? (
                  <>
                    {step("password", text.setPassword.action)}
                    {step("deactivate", text.deactivate.action)}
                  </>
                ) : (
                  step("reactivate", text.reactivate.action)
                )}
              </div>
              <PermissionSwitches
                person={person}
                action={actions.setPermission}
                onOut={(by) => setOut((before) => before + by)}
                onSet={(permission, now, at) => {
                  learn({ permissions: now }, at);
                  keepDoubts(read.id, (all) => all.filter((one) => one.permission !== permission));
                }}
                doubts={inDoubt.map(({ permission }) => permission)}
                onDoubt={(permission, asked) => {
                  doubt();
                  const since = markRequests();
                  keepDoubts(read.id, (all) => [
                    ...all.filter((one) => one.permission !== permission),
                    { permission, asked, since, closed: false },
                  ]);
                }}
                onOver={over}
                text={text}
              />
            </div>
          ) : open === "deactivate" ? (
            <DeactivateStep
              person={person}
              action={actions.deactivate}
              pending={pending}
              send={send}
              onDone={(at) => {
                learn({ active: false }, at);
                show(null);
                setDone(fill(text.deactivate.done, name));
              }}
              onOver={over}
              onCancel={close}
              text={text}
            />
          ) : open === "already" ? (
            <AlreadyActiveStep
              name={name}
              onSetPassword={() => show("password")}
              onLater={close}
              text={text}
            />
          ) : (
            <PasswordStep
              person={person}
              to={setting}
              action={actions[setting]}
              pending={pending}
              send={send}
              onGiven={(at) => {
                const on: Facts = setting === "reactivate" ? { active: true } : {};
                learn({ ...on, password: "temporary" }, at);
                show(setting === "reactivate" ? "reactivated" : "given");
              }}
              onDone={() => show(null)}
              onOver={over}
              onCancel={close}
              text={text}
            />
          )}
        </div>
      ) : null}
      {/* Always there, so what it says is announced; to the eye, the row's own badge says it, and
          no longer than that does. */}
      <p role="status" className="sr-only">
        {active ? "" : done}
      </p>
      {refusal !== "" ? (
        <ErrorLine ref={alert} tabIndex={-1} className="mt-3">
          {refusal}
        </ErrorLine>
      ) : null}
    </div>
  );
}
