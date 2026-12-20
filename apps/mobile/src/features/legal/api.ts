import type { ApiSchema } from "@jack/shared";
import { queryOptions, useMutation } from "@tanstack/react-query";

import { apiGet, apiPost, NetworkError, setSessionUser } from "@/api";

import type { LegalKind } from "./documents";

type TermsDocument = ApiSchema<"TermsDocumentOut">;
/** Pinned to a session, and cancelled by `signal` when the screen that asked is left. */
type Pinned = { auth: true; generation: number; signal?: AbortSignal };

/** A consent given on screen: the documents its line named, and the session it was given in. */
export type Consent = { kinds: readonly LegalKind[]; generation: number };

/**
 * A consent given on a list already read: the documents in force, accepted or not. `signal`
 * stops it (the account logs out): the request in flight is cancelled (the server may still have
 * recorded it), none after it is sent, and the account is not stored.
 */
export type Acceptance = Consent & { documents: readonly TermsDocument[]; signal?: AbortSignal };

/** The acceptance was stopped by its `signal` before it finished. */
export class AcceptanceStopped extends Error {
  constructor() {
    super("The acceptance was stopped");
    this.name = "AcceptanceStopped";
  }
}

const stopIfAborted = (signal: AbortSignal | undefined) => {
  if (signal?.aborted) throw new AcceptanceStopped();
};

/** The documents in force for the signed-in account, as the session that asked sees them. */
export const termsQueryKey = (generation: number) => ["me-terms", generation] as const;

export const termsQueryOptions = (generation: number) =>
  queryOptions({
    queryKey: termsQueryKey(generation),
    queryFn: ({ signal }) => apiGet("/v1/me/terms", { auth: true, signal, generation }),
    retry: false,
  });

/** The listed documents a consent still has to accept: named by its line, not accepted yet. */
export const documentsLeft = (documents: readonly TermsDocument[], kinds: readonly LegalKind[]) =>
  documents.filter((document) => !document.accepted && kinds.includes(document.kind));

/**
 * Accepts each document left, in the version the API reports (the app never picks one), then
 * stores the account as the server now has it, its `terms_required` included, and returns it.
 * Once `options.signal` aborts, the request in flight is cancelled and, should its answer land
 * anyway, it stops at the next step: nothing more is sent, nor stored.
 */
async function acceptAndRefresh(
  documents: readonly TermsDocument[],
  kinds: readonly LegalKind[],
  options: Pinned,
) {
  for (const document of documentsLeft(documents, kinds)) {
    stopIfAborted(options.signal);
    await apiPost(
      "/v1/me/terms-acceptance",
      { kind: document.kind, version: document.version },
      options,
    );
  }
  stopIfAborted(options.signal);
  const user = await apiGet("/v1/auth/me", options);
  stopIfAborted(options.signal);
  setSessionUser(user);
  return user;
}

/**
 * Records a consent: reads the documents in force (`GET /v1/me/terms`), accepts each one the line
 * named that the account has not accepted yet, then stores the account as the server now has it.
 * Nothing in force: nothing is posted. Every call is pinned to the session the consent was given
 * in, so none is sent for another account. Rejects on the first failure; what that means is the
 * caller's (sign-up goes on, and the account is asked again once signed in).
 */
export async function recordConsent({ kinds, generation }: Consent): Promise<void> {
  const options = { auth: true, generation } as const;
  const terms = await apiGet("/v1/me/terms", options);
  await acceptAndRefresh(terms.documents, kinds, options);
}

export function useRecordConsent() {
  return useMutation({ mutationFn: recordConsent });
}

/** The server still requires a document once the rest is accepted: one was published meanwhile. */
export class TermsStillRequired extends Error {
  constructor() {
    super("A document in force is still not accepted");
    this.name = "TermsStillRequired";
  }
}

/**
 * Accepts what is left of `documents` (nothing left: only the refresh), pinned to the session it
 * was read in. Rejects with `TermsStillRequired` when the refreshed account still has a document
 * to accept, so the caller reads the list again rather than letting it through, and with
 * `AcceptanceStopped` once `signal` aborts.
 */
export async function acceptTerms({
  documents,
  kinds,
  generation,
  signal,
}: Acceptance): Promise<void> {
  const user = await acceptAndRefresh(documents, kinds, { auth: true, generation, signal });
  if (user.terms_required) throw new TermsStillRequired();
}

export function useAcceptTerms() {
  return useMutation({ mutationFn: acceptTerms });
}

/**
 * Why the documents did not load or the acceptance did not go through:
 * - `offline`: no answer (no connection, or a timeout);
 * - `generic`: anything else. The API's own message is never shown.
 */
export type TermsFailure = "offline" | "generic";

export const termsFailure = (error: unknown): TermsFailure =>
  error instanceof NetworkError ? "offline" : "generic";
