import { useMutation } from "@tanstack/react-query";

import { apiGet, apiPost, setSessionUser } from "@/api";

import type { LegalKind } from "./documents";

/** A consent given on screen: the documents its line named, and the session it was given in. */
export type Consent = { kinds: readonly LegalKind[]; generation: number };

/**
 * Records a consent: reads the documents in force (`GET /v1/me/terms`), accepts each one the line
 * named that the account has not accepted yet, in the version the API reports (the app never
 * picks one), then stores the account as the server now has it, its `terms_required` included.
 * Nothing in force: nothing is posted. Every call is pinned to the session the consent was given
 * in, so none is sent for another account. Rejects on the first failure; what that means is the
 * caller's (sign-up goes on, and the account is asked again once signed in).
 */
export async function recordConsent({ kinds, generation }: Consent): Promise<void> {
  const options = { auth: true, generation };
  const terms = await apiGet("/v1/me/terms", options);
  for (const document of terms.documents) {
    if (document.accepted || !kinds.includes(document.kind)) continue;
    await apiPost(
      "/v1/me/terms-acceptance",
      { kind: document.kind, version: document.version },
      options,
    );
  }
  setSessionUser(await apiGet("/v1/auth/me", options));
}

export function useRecordConsent() {
  return useMutation({ mutationFn: recordConsent });
}
