import type { ApiSchema } from "@jack/shared";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef } from "react";

import { apiPost, ApiError, SessionExpiredError, sessionGeneration } from "@/api";

import { isRateBps } from "./money";
import type { QuoteCreate } from "./quoteDraft";
import { forgetOpportunity, refreshOpportunityFee } from "./useOpportunity";

export type SentQuote = ApiSchema<"QuoteOut">;

/**
 * How a send ended, for the form: `gone` (404, or 409 `not_quotable`: the opportunity was
 * declined, expired or closed), `alreadyQuoted` (409 `quote_exists`), `invalid` (422: a field
 * the app could not check, a platform cap), `feeChanged` (409 `fee_rate_changed`: the pro's fee is
 * not the one they were shown; nothing was stored and the opportunity is still open), `signedOut`
 * (the session ended; its own screens take over), `failed` (offline, timeout, 503 or any other
 * answer; safe to send again).
 */
export type SendFailure =
  "gone" | "alreadyQuoted" | "feeChanged" | "invalid" | "signedOut" | "failed";

const QUOTE_EXISTS = "quote_exists";
const FEE_RATE_CHANGED = "fee_rate_changed";

const isFeeRefusal = (error: unknown): error is ApiError =>
  error instanceof ApiError && error.status === 409 && error.code === FEE_RATE_CHANGED;

/** The pro's fee now, which the refusal carries; null when it holds none the app can show. */
function feeNow(refusal: ApiError): number | null {
  const rate = refusal.integer("fee_rate_bps");
  return rate !== null && isRateBps(rate) ? rate : null;
}

export function sendFailureOf(error: unknown): SendFailure {
  if (error instanceof SessionExpiredError) return "signedOut";
  // Before the other 409s, which close the opportunity. With no fee to show, it may go again: the
  // opportunity is read again meanwhile, and the API still refuses the old fee.
  if (isFeeRefusal(error)) return feeNow(error) === null ? "failed" : "feeChanged";
  if (error instanceof ApiError) {
    if (error.status === 404) return "gone";
    if (error.status === 409) return error.code === QUOTE_EXISTS ? "alreadyQuoted" : "gone";
    if (error.status === 422) return "invalid";
  }
  return "failed";
}

type SendCallbacks = {
  onSent: (quote: SentQuote) => void;
  onFailed: (failure: SendFailure) => void;
};

/**
 * Sends the pro's quote for one opportunity. A quoted dispatch is no longer the pro's
 * opportunity (its detail answers 404), so a 201, like a 404 or a 409, forgets it: the row leaves
 * the pro's list at once and the detail leaves the cache. A quote refused for its fee (#884) is
 * never sent again from here: the opportunity takes the fee of now, for the pro to go on with or
 * not. A second call while one is in flight is ignored, however fast the taps, so one press sends
 * one POST. The POST is pinned to the session the press was made in (#401): one that only starts
 * after a sign-out or another sign-in is refused before anything is sent (`signedOut`).
 */
export function useSendQuote(dispatchId: string) {
  const client = useQueryClient();
  const inFlight = useRef(false);
  // The cache work lives on the mutation, so it happens even when the form closed before the
  // answer; the form's own callbacks (below) run only while it is mounted.
  const mutation = useMutation({
    mutationFn: ({ body, generation }: { body: QuoteCreate; generation: number }) =>
      apiPost("/v1/pros/me/opportunities/{dispatch_id}/quote", body, {
        auth: true,
        generation,
        params: { dispatch_id: dispatchId },
      }),
    onSuccess: () => forgetOpportunity(client, dispatchId),
    onError: async (error) => {
      const failure = sendFailureOf(error);
      if (failure === "gone" || failure === "alreadyQuoted") {
        await forgetOpportunity(client, dispatchId);
      } else if (isFeeRefusal(error)) {
        await refreshOpportunityFee(client, dispatchId, feeNow(error));
      }
    },
    onSettled: () => {
      inFlight.current = false;
    },
  });
  const { mutate } = mutation;

  const send = useCallback(
    (body: QuoteCreate, { onSent, onFailed }: SendCallbacks) => {
      if (inFlight.current) return;
      inFlight.current = true;
      mutate(
        { body, generation: sessionGeneration() },
        {
          onSuccess: (quote) => onSent(quote),
          onError: (error) => onFailed(sendFailureOf(error)),
        },
      );
    },
    [mutate],
  );

  return { send, sending: mutation.isPending };
}
