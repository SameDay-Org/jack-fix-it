"use server";

import { redirect, unstable_rethrow } from "next/navigation";

import { ApiError, apiPost } from "@/lib/api";
import {
  type AuthResponse,
  holdsSession,
  PANEL_PATH,
  passwordChangeAuth,
  startSession,
} from "@/lib/session";

import { type ChangeError, problemWith, type Refusal, typedIn } from "./change";

const say = (error: ChangeError, amount: number | null = null): Refusal => ({ error, amount });

/** What the form says to a change that failed, with the session still alive. */
function refusalOf(failure: unknown): Refusal {
  // Not an answer from the API (a timeout, a dropped connection): it may have saved it.
  if (!(failure instanceof ApiError)) return say("unconfirmed");
  switch (failure.status) {
    case 401:
      // The API never says which of the two: a wrong password, or a temporary one that expired.
      return say(failure.code === "invalid_credentials" ? "wrong_or_expired" : "unavailable");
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
 * `passwordChangeAuth()`, which only an account with a temporary password passes, and only the
 * one the page was drawn for (`userId`, bound by the page). The API ends every session of the
 * account, this one included, and answers with a new one: it is stored as a login's is, under a
 * new session id, and the panel's home opens. A session that is over ends at the sign-in, which
 * says why. No password is ever logged, put in an address or sent back: only a refusal comes back.
 */
export async function changePassword(userId: string, form: FormData): Promise<Refusal> {
  const problem = problemWith(form);
  if (problem !== null) return say(problem);

  let credentials: RequestInit;
  try {
    credentials = await passwordChangeAuth(userId);
  } catch (failure) {
    unstable_rethrow(failure); // where the session check sends the person must leave
    // The API is down or busy, and nothing was sent: the form says so, with what was typed still
    // in its fields. (When this very press had renewed the session, its new cookies make Next
    // draw the page again too, and the page's own check may then leave for another screen.)
    return say("unavailable");
  }

  let tokens: AuthResponse;
  try {
    tokens = await apiPost(
      "/v1/auth/password/change",
      {
        current_password: typedIn(form, "current_password"),
        new_password: typedIn(form, "new_password"),
      },
      credentials,
    );
  } catch (failure) {
    // Another change that was saved while this one was out has ended the session, and the API may
    // answer as it does to a wrong password (#887). The check leaves if so; when it can't tell,
    // neither can the form.
    if (failure instanceof ApiError && failure.status === 401) {
      try {
        await passwordChangeAuth(userId);
      } catch (unknown) {
        unstable_rethrow(unknown);
        return say("unconfirmed");
      }
    }
    return refusalOf(failure);
  }
  // Nothing to sign in with, and a password that may have been saved.
  if (!holdsSession(tokens)) return say("unconfirmed");
  await startSession(tokens);
  redirect(PANEL_PATH);
}
