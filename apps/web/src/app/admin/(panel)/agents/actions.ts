"use server";

import { revalidatePath } from "next/cache";
import { unstable_rethrow } from "next/navigation";

import { ApiError, apiPost, apiPut } from "@/lib/api";
import { staffActionAuth } from "@/lib/session";

import { typedIn } from "../../change-password/change";
import { isPermission, type Permission } from "../permissions";
import { isUuid } from "../support/tickets";
import { type AgentError, AGENTS_PATH, type Answer, newAgentIn } from "./agents";

const refused = (error: AgentError, amount: number | null = null): Answer<never> => ({
  done: null,
  problem: { error, amount },
  at: Date.now(),
});

/** The 409s, by the API's code. */
const CONFLICTS: Readonly<Record<string, AgentError>> = {
  email_already_registered: "email_taken",
  agent_already_inactive: "already_inactive",
  agent_already_active: "already_active",
};

function refusalOf(failure: unknown): Answer<never> {
  // Not an answer from the API (a timeout, a dropped connection), or an error that may have come
  // after the change was saved (#953): it may have gone through.
  if (!(failure instanceof ApiError) || failure.status >= 500) return refused("unconfirmed");
  switch (failure.status) {
    case 403:
      return refused("forbidden");
    case 404:
      return refused("not_found");
    case 409:
      return refused(CONFLICTS[failure.code ?? ""] ?? "unavailable");
    case 422:
      // The API names the limit that was broken (#856); it is never written here.
      if (failure.minLength !== null) return refused("too_short", failure.minLength);
      if (failure.maxLength !== null) return refused("too_long", failure.maxLength);
      return refused(failure.code === "same_password" ? "same_password" : "not_accepted");
    default:
      return refused("unavailable");
  }
}

/** The refusals of a list that is old: someone changed the team since it was read. */
const LIST_IS_OLD: readonly AgentError[] = [
  "email_taken",
  "not_found",
  "already_inactive",
  "already_active",
];

/**
 * Sends one change to the API, once: a call that did not answer is never sent again from here. A
 * server action is a public endpoint, so it checks the staff session itself; the API checks that
 * it is an admin's and records the change in the audit log.
 */
async function send<Done>(call: (auth: RequestInit) => Promise<Done>): Promise<Answer<Done>> {
  let auth: RequestInit;
  try {
    auth = await staffActionAuth();
  } catch (failure) {
    unstable_rethrow(failure); // the session is over, or cannot be renewed now: another page says so
    return refused("unavailable"); // the API did not say whose session it is: nothing was sent
  }
  try {
    const done = await call(auth);
    return { done, problem: null, at: Date.now() };
  } catch (failure) {
    const refusal = refusalOf(failure);
    if (refusal.problem && LIST_IS_OLD.includes(refusal.problem.error)) {
      revalidatePath(AGENTS_PATH);
    }
    return refusal;
  }
}

/**
 * Creates an agent with the temporary password the admin typed (#857). Answers the login the API
 * stored, for the admin to hand over. The password goes to the API and nowhere else: not in the
 * answer, a log, an address or a cookie.
 *
 * Once it is set the list is not read again here, nor by the other two that set one: the answer
 * would bring the whole page with it, and if that could not be drawn it would take the password off
 * the screen, the only place where it still is. The page asks for it when the password leaves the
 * screen. Next brings the page all the same with an answer that also renews the session, since that
 * sets cookies: if that redraw fails, the way on is to set another password.
 */
export async function createAgent(form: FormData): Promise<Answer<{ login: string }>> {
  const agent = newAgentIn(form);
  // The form says which field; this is what is left for a call that did not come from it.
  if (Array.isArray(agent)) return refused("not_accepted");
  return send(async (auth) => {
    const { email } = await apiPost("/v1/admin/agents/temporary", agent, auth);
    return { login: email };
  });
}

/** A new temporary password for an agent, whom the API then signs out everywhere (#857). */
export async function setTemporaryPassword(agentId: string, form: FormData): Promise<Answer<true>> {
  if (!isUuid(agentId)) return refused("not_found");
  const password = typedIn(form, "temporary_password");
  if (password === "") return refused("temporary_password");
  return send<true>(async (auth) => {
    await apiPut(
      "/v1/admin/agents/{user_id}/temporary-password",
      { temporary_password: password },
      { ...auth, params: { user_id: agentId } },
    );
    return true;
  });
}

/**
 * Turns one of an agent's permissions on or off (#726), and has the list read again. Answers all
 * the agent has now. Asking for what is so already changes nothing, so it can be asked again.
 */
export async function setPermission(
  agentId: string,
  permission: Permission,
  granted: boolean,
): Promise<Answer<Permission[]>> {
  if (!isUuid(agentId)) return refused("not_found");
  if (!isPermission(permission) || typeof granted !== "boolean") return refused("not_accepted");
  return send(async (auth) => {
    const { permissions } = await apiPut(
      "/v1/admin/agents/{user_id}/permissions/{permission}",
      { granted },
      { ...auth, params: { user_id: agentId, permission } },
    );
    revalidatePath(AGENTS_PATH);
    return permissions;
  });
}

/** The reason typed, as the API takes it; undefined when there is none. */
function reasonIn(form: FormData): { reason: string } | undefined {
  // A form sends a line break as two characters; the limit counts one.
  const reason = typedIn(form, "reason").replace(/\r\n?/g, "\n").trim();
  return reason === "" ? undefined : { reason };
}

/** Suspends an agent, whom the API then signs out everywhere, and has the list read again. */
export async function deactivateAgent(agentId: string, form: FormData): Promise<Answer<true>> {
  if (!isUuid(agentId)) return refused("not_found");
  return send<true>(async (auth) => {
    await apiPost("/v1/admin/agents/{user_id}/deactivate", reasonIn(form), {
      ...auth,
      params: { user_id: agentId },
    });
    revalidatePath(AGENTS_PATH);
    return true;
  });
}

/**
 * Makes a suspended agent active again with a new temporary password. The API takes no other way:
 * someone else may know the one from before (#885). Its address is written out here, and not shared
 * with the deactivation's: the compiler then checks this body, whose password that one has not.
 */
export async function reactivateAgent(agentId: string, form: FormData): Promise<Answer<true>> {
  if (!isUuid(agentId)) return refused("not_found");
  const password = typedIn(form, "temporary_password");
  if (password === "") return refused("temporary_password");
  return send<true>(async (auth) => {
    await apiPost(
      "/v1/admin/agents/{user_id}/reactivate",
      { temporary_password: password, ...reasonIn(form) },
      { ...auth, params: { user_id: agentId } },
    );
    return true;
  });
}
