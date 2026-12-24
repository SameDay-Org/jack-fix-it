"use server";

import { redirect, unstable_rethrow } from "next/navigation";

import { ApiError, apiPost } from "@/lib/api";
import {
  type AuthResponse,
  endSession,
  LOGIN_PATH,
  PANEL_PATH,
  passwordChangeAuth,
  startSession,
} from "@/lib/session";

import { type ChangeError, type ChangeState, problemWith, typedIn } from "./change";

const say = (error: ChangeError, amount: number | null = null): ChangeState => ({ error, amount });

/** What the form says to a call that failed; null when the session is over. */
function refusalOf(failure: unknown): ChangeState | null {
  if (!(failure instanceof ApiError)) return say("unavailable"); // network or configuration
  switch (failure.status) {
    case 401:
      // The API never says which of the two: a wrong password, or a temporary one that expired.
      return failure.code === "invalid_credentials" ? say("wrong_or_expired") : null;
    case 422:
      if (failure.code === "same_password") return say("same");
      // The API names the limit that was broken (#856); it is never written here.
      if (failure.minLength !== null) return say("too_short", failure.minLength);
      return failure.maxLength === null ? say("not_accepted") : say("too_long", failure.maxLength);
    case 429:
      return failure.retryAfterSeconds === null
        ? say("rate_limited")
        : say("rate_limited_in", Math.ceil(failure.retryAfterSeconds / 60));
    default:
      return say("unavailable");
  }
}

/**
 * The staff member's own password in place of the temporary one an admin typed (#857). A server
 * action is a public endpoint: it checks the form again and takes the session from
 * `passwordChangeAuth()`, which only an account with a temporary password passes. The API ends
 * every session of the account, this one included, and answers with a new one: it is stored as
 * a login's is, under a new session id, and the panel's home opens. A session that is over ends
 * here, at the sign-in. No password is ever logged, put in an address or sent back.
 */
export async function changePassword(_previous: ChangeState, form: FormData): Promise<ChangeState> {
  const problem = problemWith(form);
  if (problem !== null) return say(problem);

  let tokens: AuthResponse;
  try {
    // The session check is in here too: an API that is down answers in the form, whose fields
    // keep what was typed, and not with the panel's error screen.
    tokens = await apiPost(
      "/v1/auth/password/change",
      {
        current_password: typedIn(form, "current_password"),
        new_password: typedIn(form, "new_password"),
      },
      await passwordChangeAuth(),
    );
  } catch (failure) {
    unstable_rethrow(failure); // where the session check sends the person must leave
    const refusal = refusalOf(failure);
    if (refusal !== null) return refusal;
    await endSession();
    redirect(LOGIN_PATH);
  }
  await startSession(tokens);
  redirect(PANEL_PATH);
}
