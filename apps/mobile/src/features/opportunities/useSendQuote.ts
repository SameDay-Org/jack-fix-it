import type { ApiSchema } from "@jack/shared";
import {
  skipToken,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useCallback, useRef } from "react";

import { apiPost, ApiError, SessionExpiredError, sessionGeneration } from "@/api";

import { isRateBps } from "./money";
import type { QuoteCreate } from "./quoteDraft";
import { forgetOpportunity, opportunityQueryKey, refreshOpportunityFee } from "./useOpportunity";

export type SentQuote = ApiSchema<"QuoteOut">;

/**
 * How a send ended, for the form: `gone` (404, or 409 `not_quotable`: the opportunity was
 * declined, expired or closed), `alreadyQuoted` (409 `quote_exists`), `invalid` (422: a field
 * the app could not check, a platform cap), `feeChanged` (409 `fee_rate_changed`: the pro's fee is
 * not the one they were shown; this send stored nothing, the opportunity is still open), `signedOut`
 * (the session ended; its own screens take over), `unconfirmed` (offline, timeout, 503 or any
 * other answer, a 409 with no reason the app knows included (#943): the quote may be stored, since
 * the API's yes can get lost on its way; safe to send again, because the API takes one quote per
 * pro on each request).
 */
export type SendFailure =
  "gone" | "alreadyQuoted" | "feeChanged" | "invalid" | "signedOut" | "unconfirmed";

const NOT_QUOTABLE = "not_quotable";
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
  // With no fee to show, it is an answer the app can't read: the opportunity is read again, and the
  // API still refuses the old fee.
  if (isFeeRefusal(error)) return feeNow(error) === null ? "unconfirmed" : "feeChanged";
  if (error instanceof ApiError) {
    if (error.status === 404) return "gone";
    if (error.status === 409 && error.code === QUOTE_EXISTS) return "alreadyQuoted";
    // Closed only when the API says so. A 409 whose reason was lost on the way (its body cut or
    // empty) can also be for a quote already stored, or for the fee of an open opportunity.
    if (error.status === 409 && error.code === NOT_QUOTABLE) return "gone";
    if (error.status === 422) return "invalid";
  }
  return "unconfirmed";
}

/** The answers by which the API says that this very send stored nothing. */
const REFUSED: ReadonlySet<SendFailure> = new Set(["feeChanged", "gone", "invalid"]);

/**
 * The sends that may have stored the pro's quote: each one from its press until the API refuses
 * that very one. Another send's answer says nothing of it, a refusal for the fee included: a send
 * that the app gave up on can still reach the API after the next one was refused. One that is
 * known to be stored stays too, for the 404 that its opportunity answers from then on. Kept in the
 * session's cache, not on the form: a form can close, or open again, before the answer.
 */
type OpenSend = { dispatchId: string; attempt: number };
type OpenSends = readonly OpenSend[];
const OPEN_SENDS_KEY = ["quotes-open-sends"] as const;
const NONE: OpenSends = [];
let lastAttempt = 0;

function setOpenSends(client: QueryClient, change: (sends: OpenSends) => OpenSends): void {
  // Built with its gcTime first: `setQueryData` alone would make a query that is collected.
  client.getQueryCache().build<OpenSends>(client, { queryKey: OPEN_SENDS_KEY, gcTime: Infinity });
  client.setQueryData<OpenSends>(OPEN_SENDS_KEY, (sends = NONE) => change(sends));
}

const useOpenSends = (dispatchId: string): OpenSends =>
  (
    useQuery<OpenSends>({
      queryKey: OPEN_SENDS_KEY,
      queryFn: skipToken,
      staleTime: Infinity,
      gcTime: Infinity,
    }).data ?? NONE
  ).filter((send) => send.dispatchId === dispatchId);

type Send = { body: QuoteCreate; generation: number; attempt: number };

type SendCallbacks = {
  onSent: (quote: SentQuote) => void;
  onFailed: (failure: SendFailure) => void;
};

/**
 * Sends the pro's quote for one opportunity. A quoted dispatch is no longer the pro's
 * opportunity (its detail answers 404), so a 201, like a 404 or a 409, forgets it: the row leaves
 * the pro's list at once and the detail leaves the cache. A quote refused for its fee (#884) is
 * never sent again from here: the opportunity takes the fee of now, for the pro to go on with or
 * not. A read of the opportunity still out at the press is cancelled, so none lands over the send
 * with a fee the pro never saw, and the opportunity is read again after any failure that leaves it
 * open. A second call while one is in flight is ignored, however fast the taps, so one press sends
 * one POST. The POST is pinned to the session the press was made in (#401): one that only starts
 * after a sign-out or another sign-in is refused before anything is sent (`signedOut`).
 *
 * `unconfirmed`: a send other than the one on its way from here may have stored the quote, so
 * nothing may say that it wasn't sent. The opportunity's own reads can't tell: one can be older
 * than the quote, and a 404 also means that it closed.
 */
export function useSendQuote(dispatchId: string) {
  const client = useQueryClient();
  const inFlight = useRef(false);
  const openSends = useOpenSends(dispatchId);
  // The cache work lives on the mutation, so it happens even when the form closed before the
  // answer; the form's own callbacks (below) run only while it is mounted.
  const mutation = useMutation({
    mutationFn: async ({ body, generation }: Send) => {
      await client.cancelQueries({ queryKey: opportunityQueryKey(dispatchId), exact: true });
      return apiPost("/v1/pros/me/opportunities/{dispatch_id}/quote", body, {
        auth: true,
        generation,
        params: { dispatch_id: dispatchId },
      });
    },
    onSuccess: () => forgetOpportunity(client, dispatchId),
    onError: async (error, { attempt }) => {
      const failure = sendFailureOf(error);
      if (failure === "signedOut") return;
      if (REFUSED.has(failure)) {
        setOpenSends(client, (sends) => sends.filter((send) => send.attempt !== attempt));
      }
      if (failure === "gone" || failure === "alreadyQuoted") {
        await forgetOpportunity(client, dispatchId);
      } else {
        await refreshOpportunityFee(client, dispatchId, isFeeRefusal(error) ? feeNow(error) : null);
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
      const attempt = ++lastAttempt;
      mutate(
        { body, generation: sessionGeneration(), attempt },
        {
          onSuccess: (quote) => onSent(quote),
          onError: (error) => onFailed(sendFailureOf(error)),
        },
      );
      // After `mutate`, so no frame shows this send as another one that may be stored.
      setOpenSends(client, (sends) => [...sends, { dispatchId, attempt }]);
    },
    [client, dispatchId, mutate],
  );

  const ownAttempt = mutation.isPending ? mutation.variables.attempt : null;
  return {
    send,
    sending: mutation.isPending,
    unconfirmed: openSends.some(({ attempt }) => attempt !== ownAttempt),
  };
}
