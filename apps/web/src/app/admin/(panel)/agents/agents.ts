import type { components } from "@jack/shared";

import { nameInput } from "@/features/request-flow/input";
import { toLocale } from "@/i18n/locale";
import { emailInput } from "@/lib/public-form/email";

import { AMOUNT, typedIn } from "../../change-password/change";
import type { Permission } from "../permissions";

/*
 * The team's page (#857) as plain values and functions: what the page, its forms and their
 * server actions all go by. No React and no server import: the browser takes it as it is.
 */

export type TeamMember = components["schemas"]["TeamMemberOut"];

export const AGENTS_PATH = "/admin/agents";

/** The longest reason the API takes (AgentStatusChangeIn.reason); it checks again. */
export const REASON_MAX_LENGTH = 500;

/**
 * What the list says of a password. The API answers `own` for an agent who was invited and never
 * chose one too: what is true then is the invite's state, and with the invite revoked, that there
 * is no password.
 */
export type PasswordShown =
  components["schemas"]["PasswordState"] | "invite_pending" | "invite_expired" | "none";

export function passwordShown({
  password_state: state,
  invite,
}: Pick<TeamMember, "password_state" | "invite">): PasswordShown {
  if (state !== "own" || invite === null || invite.state === "accepted") return state;
  return invite.state === "revoked" ? "none" : `invite_${invite.state}`;
}

/** The fields of a new agent that can be wrong before anything is sent. */
export type AgentField = "first_name" | "last_name" | "email" | "temporary_password";

export type NewAgent = components["schemas"]["TemporaryAgentIn"];

/**
 * The new agent a form holds, as the API takes it, or the fields that keep it from being one, in
 * the form's order. The rules are the API's own, to spare a trip: the API has the last word, and
 * the only one on how long a password must be.
 */
export function newAgentIn(form: FormData): NewAgent | AgentField[] {
  const firstName = nameInput(form.get("first_name"));
  const lastName = nameInput(form.get("last_name"));
  const email = emailInput(form.get("email"));
  const password = typedIn(form, "temporary_password");
  const wrong: AgentField[] = [];
  if (firstName === null) wrong.push("first_name");
  if (lastName === null) wrong.push("last_name");
  if (email === null) wrong.push("email");
  if (password === "") wrong.push("temporary_password");
  if (firstName === null || lastName === null || email === null || password === "") return wrong;
  return {
    first_name: firstName,
    last_name: lastName,
    email,
    locale: toLocale(typedIn(form, "locale")), // the form offers no other
    temporary_password: password,
  };
}

/** Why nothing changed, or why nobody knows, each with its own sentence (`admin.agents.errors`). */
export type AgentError =
  // Seen before anything is sent to the API.
  | AgentField
  // The API's refusals.
  | "email_taken"
  | "too_short"
  | "too_long"
  | "same_password"
  | "not_accepted"
  | "forbidden"
  | "not_found"
  | "already_inactive"
  | "already_active"
  | "unavailable"
  // No answer came back, or an error of the server's own (a 5xx): it may have gone through.
  | "unconfirmed"
  // And then the API says that the address has an account: that one, or one that was there before.
  | "maybe_made";

/**
 * What the page says of a try that failed. `amount` is the number in its sentence, when it has
 * one: the characters the API asks for. Never what was typed.
 */
export type Problem = { error: AgentError; amount: number | null };

/**
 * All a server action answers: what came of it, or what is wrong, and when that was known (`at`),
 * by the same clock as the time a list was read (`AgentRow`). Never a password.
 */
export type Answer<Done> = { at: number } & (
  { done: Done; problem: null } | { done: null; problem: Problem }
);

/** The field an error is about, which shows it and takes the focus; none for the whole form. */
export const FIELD_OF: Readonly<Partial<Record<AgentError, AgentField>>> = {
  first_name: "first_name",
  last_name: "last_name",
  email: "email",
  email_taken: "email",
  maybe_made: "email",
  temporary_password: "temporary_password",
  too_short: "temporary_password",
  too_long: "temporary_password",
  same_password: "temporary_password",
};

/** Where a sentence the page hands to a control leaves room for a name (`AMOUNT`: for a number). */
export const NAME = "{{name}}";

/** A sentence with its name and its number in place. */
export function fill(sentence: string, name: string, amount: number | null = null): string {
  // Functions, so that nothing in a name is read as a pattern.
  return sentence.replaceAll(NAME, () => name).replaceAll(AMOUNT, () => String(amount));
}

/** How the page calls someone: their name, or the address of an account that has none. */
export function nameOf({
  first_name: first,
  last_name: last,
  email,
}: Pick<TeamMember, "first_name" | "last_name" | "email">): string {
  return [first, last].filter(Boolean).join(" ").trim() || email;
}

/** Someone on the team, as their row draws them. */
export type Person = {
  id: string;
  name: string;
  email: string;
  role: TeamMember["role"];
  /** The viewer. */
  own: boolean;
  active: boolean;
  password: PasswordShown;
  /** What they may do in the panel (#726): an admin, everything. */
  permissions: readonly Permission[];
  /** Only an agent's account is changed here, and only when it is on or off: no other state. */
  manageable: boolean;
};

export function personOf(member: TeamMember, viewer: string): Person {
  const { id, email, role, status } = member;
  const own = id === viewer;
  const active = status === "active";
  return {
    id,
    name: nameOf(member),
    email,
    role,
    own,
    active,
    password: passwordShown(member),
    permissions: member.permissions,
    manageable: role === "agent" && !own && (active || status === "suspended"),
  };
}
