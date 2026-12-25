"use client";

import { useId, useState } from "react";

import { Switch } from "@/components/panel/switch";

import { type Permission, PERMISSIONS } from "../permissions";
import { type AgentError, type Answer, fill, type Person } from "./agents";
import { ErrorLine } from "./parts";
import type { AgentRowText } from "./text";
import { useSend } from "./use-send";

export type SetPermission = (
  agentId: string,
  permission: Permission,
  granted: boolean,
) => Promise<Answer<Permission[]>>;

type SwitchesProps = {
  person: Person;
  action: SetPermission;
  /** One more change is out (1), or one less (-1): the row stays open for what comes of it. */
  onOut: (by: 1 | -1) => void;
  /** Everything the agent has now, by the API's answer. */
  onSet: (permissions: Permission[], at: number) => void;
  /** A change got no answer: the list is to be read again, once nothing is open. */
  onDoubt: () => void;
  /** There is nothing left to change here: the row says why. */
  onOver: (error: AgentError, at: number) => void;
  text: AgentRowText;
};

/**
 * What an agent may do in the panel (#726): a switch for each permission, which counts from the
 * press. Each one waits for its own answer, so several can be pressed one after the other.
 */
export function PermissionSwitches(props: SwitchesProps) {
  const title = useId();
  const { permissions: text } = props.text;
  return (
    <section aria-labelledby={title} data-part="permissions" className="flex flex-col gap-1">
      <h2 id={title} className="text-sm font-semibold text-panel-ink">
        {text.title}
        <span className="sr-only">: {props.person.name}</span>
      </h2>
      <p className="max-w-prose text-xs text-panel-muted">{text.note}</p>
      <ul className="grid gap-x-8 gap-y-2 md:grid-cols-2">
        {PERMISSIONS.map((permission) => (
          <li key={permission}>
            <PermissionSwitch permission={permission} {...props} />
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * One permission. While its change is out the switch shows what was asked for and says that it is
 * being saved. Refused, it goes back, with the reason under it.
 */
function PermissionSwitch({
  permission,
  person: { id, name, permissions },
  action,
  onOut,
  onSet,
  onDoubt,
  onOver,
  text,
}: SwitchesProps & { permission: Permission }) {
  const hint = useId();
  const { pending, send } = useSend("");
  const [asked, setAsked] = useState(false);
  const [error, setError] = useState<AgentError | null>(null);
  const granted = permissions.includes(permission);
  // Why a change was not made, or may not have been, stays until it is seen to be made. Not until
  // any newer list: one that another change brought may be from before this one was tried.
  if (error !== null && granted === asked) setError(null);
  const on = pending ? asked : granted;

  const press = () => {
    if (pending) return;
    setAsked(!on);
    setError(null);
    onOut(1);
    send(
      new FormData(),
      () => action(id, permission, !on),
      ({ done, problem, at }) => {
        onOut(-1);
        if (problem === null) onSet(done, at);
        else if (problem.error === "not_found") onOver(problem.error, at);
        else {
          setError(problem.error);
          if (problem.error === "unconfirmed") onDoubt();
        }
      },
    );
  };

  return (
    <>
      <Switch
        checked={on}
        label={text.permissions.names[permission]}
        // As wide whatever it says, or a long name would wrap another way while it is saved.
        state={
          <span className="inline-block min-w-18 text-right">
            {pending ? text.saving : on ? text.permissions.on : text.permissions.off}
          </span>
        }
        aria-describedby={hint}
        aria-disabled={pending ? true : undefined}
        onClick={press}
      />
      <p id={hint} className="text-xs text-panel-muted">
        {text.permissions.hints[permission]}
      </p>
      {error !== null ? <ErrorLine>{fill(text.errors[error], name)}</ErrorLine> : null}
    </>
  );
}
