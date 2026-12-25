import type { ApiSchema } from "@jack/shared";
import { queryOptions, skipToken, useQuery, type QueryClient } from "@tanstack/react-query";

import {
  ApiError,
  apiGet,
  apiPost,
  isCurrentGeneration,
  NetworkError,
  SessionExpiredError,
  useSession,
  useSessionGeneration,
} from "@/api";
import { invalidateMyRequests } from "@/features/history/useMyRequests";
import { customerJobQueryKey, refreshCustomerJob } from "@/features/jobs/api";
import type { CustomerJob } from "@/features/jobs/phase";
import { refreshJob } from "@/features/pro-jobs/api";
import { myRequestQueryKey, myRequestQueryOptions } from "@/features/quotes/useMyRequest";
import { quotesQueryKey } from "@/features/quotes/useRequestQuotes";

export type CancelPreview = ApiSchema<"CancelPreviewOut">;
export type Cancellation = ApiSchema<"CancellationOut">;
export type JobCancellation = ApiSchema<"CustomerJobCancellation">;
export type CancelReason = ApiSchema<"CustomerCancelReason">;
export type CancelBody = ApiSchema<"CustomerCancelIn">;
export type RequestStatus = ApiSchema<"RequestStatus">;
export type RequestCancellation = ApiSchema<"RequestCancellationOut">;

/** The reasons, in the order the screen lists them (`CustomerCancelReason` in the API). */
export const CANCEL_REASONS: readonly CancelReason[] = [
  "changed_my_mind",
  "found_another_pro",
  "pro_late",
  "other",
];

export type ProCancelReason = ApiSchema<"ProCancelReason">;
export type ProCancelBody = ApiSchema<"ProCancelIn">;
export type ProCancellation = ApiSchema<"ProCancellationOut">;

/** The pro's reasons, in the order their screen lists them (`ProCancelReason` in the API). */
export const PRO_CANCEL_REASONS: readonly ProCancelReason[] = [
  "cannot_make_it",
  "customer_unreachable",
  "scope_changed",
  "other",
];

/**
 * The job's statuses the API lets its customer or its pro cancel (arrived is on the way, checked
 * in): only these ask for the customer's preview or offer the pro's cancel.
 */
const CANCELLABLE: ReadonlySet<string> = new Set(["scheduled", "on_the_way"]);
export const mayCancel = (status: string): boolean => CANCELLABLE.has(status);

/**
 * The request's statuses its customer may cancel with `POST /v1/requests/{id}/cancel` (#652): sent,
 * no quote accepted yet. Free: it has no fee. Once a quote is accepted, the job's own cancel
 * (and its fee rule) takes over.
 */
const REQUEST_CANCELLABLE: ReadonlySet<RequestStatus> = new Set<RequestStatus>([
  "received",
  "reviewing",
  "finding_pro",
  "quote_ready",
]);
export const mayCancelRequest = (status: RequestStatus): boolean => REQUEST_CANCELLABLE.has(status);

/**
 * When the API last refused this request's cancel in this session (409/404: a quote was accepted,
 * it expired, it is not the caller's). It outlives the request's screen, so leaving and reopening
 * the request never brings the action back from the status cached before the refusal: only a read
 * of the request started after it decides again (`cancelHeld`). Kept in the QueryClient under the
 * session's generation, never fetched and never collected, so a sign-out's `clear()` takes it (as
 * the job's own refusal, `isJobDenied`).
 */
const cancelRefusedKey = (requestId: string, generation: number) =>
  ["request-cancel-refused", requestId, generation] as const;

/**
 * Records a refusal, then reads the request again. A read of it still on its way was sent before
 * the refusal: it is cancelled (`cancelRefetch`) rather than let land after it, so every read that
 * lands from here on was started after the refusal.
 */
export function recordCancelRefused(
  client: QueryClient,
  requestId: string,
  generation: number,
): void {
  const queryKey = cancelRefusedKey(requestId, generation);
  // Built with its gcTime first: `setQueryData` alone would make a query that is collected.
  client.getQueryCache().build<number>(client, { queryKey, gcTime: Infinity });
  client.setQueryData<number>(queryKey, Date.now());
  void client.refetchQueries(
    { queryKey: myRequestQueryKey(requestId), exact: true },
    { cancelRefetch: true },
  );
}

/**
 * Whether a refusal still holds the action back over the request read at `readAt` (its
 * `dataUpdatedAt`). A read that landed in the same millisecond as the refusal landed before it
 * (the refusal is recorded after the reads it may follow, and a read on its way is cancelled), so
 * only a later one lifts it.
 */
export const cancelHeld = (refusedAt: number | null, readAt: number): boolean =>
  refusedAt !== null && readAt <= refusedAt;

/** When this session last had the request's cancel refused (`recordCancelRefused`), if ever. */
export function useCancelRefusedAt(requestId: string): number | null {
  const generation = useSessionGeneration();
  const { data } = useQuery<number>({
    queryKey: cancelRefusedKey(requestId, generation),
    queryFn: skipToken,
    staleTime: Infinity,
    gcTime: Infinity,
  });
  return data ?? null;
}

/**
 * Cancels the customer's request before any quote is accepted. The API takes no body and answers
 * a request already cancelled with the same 200, so a double tap or a retry cancels once. The
 * request, its quotes and the request lists are read again. Pinned to the session it was asked in.
 */
export async function cancelRequest(
  client: QueryClient,
  requestId: string,
  generation: number,
): Promise<RequestCancellation> {
  const answer = await apiPost("/v1/requests/{request_id}/cancel", undefined, {
    auth: true,
    generation,
    params: { request_id: requestId },
  });
  if (!isCurrentGeneration(generation)) return answer;
  void client.invalidateQueries({ queryKey: myRequestQueryKey(requestId) });
  void client.invalidateQueries({ queryKey: quotesQueryKey(requestId) });
  void invalidateMyRequests(client);
  return answer;
}

/**
 * Why a request's cancel did not answer as a success, as the toast says it (`null`: the session
 * ended). Only `closed` (409/404: a quote was accepted, the request expired or is not the caller's)
 * and `rateLimited` (429, turned away before the cancel ran) are definite. `offline` (no answer, a
 * timeout) and `failed` (a 5xx) are not: the cancel may have gone through before the answer was
 * lost, so the request is read again (`rereadAfterUnansweredCancel`) before anything is said.
 */
export type RequestCancelFailure = "offline" | "closed" | "rateLimited" | "failed";

export function requestCancelFailureOf(error: unknown): RequestCancelFailure | null {
  if (error instanceof SessionExpiredError) return null;
  if (error instanceof NetworkError) return "offline";
  if (isRateLimited(error)) return "rateLimited";
  // A quote was accepted, the request expired, or it is no longer the caller's: read it again.
  if (error instanceof ApiError && (error.status === 409 || error.status === 404)) return "closed";
  return "failed";
}

/**
 * What a fresh read of the request says after a cancel that got no answer (`offline`, `failed`):
 * `cancelled`, the cancel went through; `closed`, it can no longer be cancelled (a quote was
 * accepted, it expired); `unconfirmed`, the request still reads as open or could not be read, and
 * nothing says whether the cancel will land (a timed-out one may still), so trying again is the
 * way to know: the API answers a repeat cancel with the same 200. `null`: the session ended. The
 * request's quotes and the request lists are read again too, since they may have changed.
 */
export type UnansweredCancelOutcome = "cancelled" | "closed" | "unconfirmed";

export async function rereadAfterUnansweredCancel(
  client: QueryClient,
  requestId: string,
  generation: number,
): Promise<UnansweredCancelOutcome | null> {
  let status: RequestStatus | null;
  try {
    status = (await client.fetchQuery({ ...myRequestQueryOptions(requestId), staleTime: 0 }))
      .status;
  } catch (error) {
    if (error instanceof SessionExpiredError) return null;
    status = null;
  }
  if (!isCurrentGeneration(generation)) return null;
  void client.invalidateQueries({ queryKey: quotesQueryKey(requestId) });
  void invalidateMyRequests(client);
  if (status === "cancelled") return "cancelled";
  return status === null || mayCancelRequest(status) ? "unconfirmed" : "closed";
}

/** The cancel screen's route over the job. */
export const cancelJobHref = (requestId: string) =>
  ({ pathname: "/requests/[id]/cancel", params: { id: requestId } }) as const;

/** The pro's cancel screen, over their job screen. */
export const proCancelHref = (jobId: string) =>
  ({ pathname: "/jobs/[id]/cancel", params: { id: jobId } }) as const;

/**
 * What cancelling the job now would cost, computed by the API (`GET …/cancel-preview`): the fee it
 * keeps (none before the pro is on the way) and what goes back to the customer. The phone never
 * works an amount out. A 409 means the job cannot be cancelled now. Keyed by the session's
 * generation, which pins the call, so another session's answer never lands here.
 */
export const cancelPreviewKey = (jobId: string, generation: number) =>
  ["cancel-preview", jobId, generation] as const;

export const cancelPreviewQueryOptions = (jobId: string, generation: number) =>
  queryOptions({
    queryKey: cancelPreviewKey(jobId, generation),
    queryFn: ({ signal }) =>
      apiGet("/v1/jobs/{job_id}/cancel-preview", {
        auth: true,
        signal,
        generation,
        params: { job_id: jobId },
      }),
    retry: false,
  });

export function useCancelPreview(jobId: string | undefined, { enabled = true } = {}) {
  const generation = useSessionGeneration();
  const signedIn = useSession().status === "signedIn";
  return useQuery({
    ...cancelPreviewQueryOptions(jobId ?? "", generation),
    enabled: enabled && signedIn && jobId !== undefined,
  });
}

/** The API says the job cannot be cancelled now (or not before staff look at its payment). */
export type Refusal = "notAllowed" | "needsReview";

export function refusalOf(error: unknown): Refusal | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  if (error.code === "cancel_needs_review") return "needsReview";
  return error.code === "cancel_not_allowed" ? "notAllowed" : null;
}

/**
 * The API asked this customer to wait (429: too many previews or cancels in a row). A preview
 * that answered so tells nothing about the cost, held numbers included: the action and the form
 * stay closed, with a retry, until it answers again.
 */
export const isRateLimited = (error: unknown): boolean =>
  error instanceof ApiError && error.status === 429;

/**
 * Which of two refund states stays when nothing says which is newer, in the order the API stores
 * Stripe's own (`stripe_status_rank`): Stripe can fail a refund that it had sent. The API's "failed"
 * also covers a refund whose answer from Stripe got lost, and that one can still turn out sent. The
 * job then says failed until a read works, which sends the customer to John: the safe side.
 */
const REFUND_RANK: Record<Cancellation["refund_status"], number> = {
  none: 0,
  pending: 1,
  succeeded: 2,
  failed: 3,
};

/**
 * What the cancel's answer knows of the refund, kept on the job every screen shows. The API commits
 * the cancel before it answers, so a read of the job on its way meanwhile (the app came back to the
 * front) can land first, and either can be the older of the two: the state further on
 * (`REFUND_RANK`) stays, so the cancel's answer never turns a refund known to have failed into sent.
 * A read still in flight is cancelled first, as a confirmation does (`confirmJob`), so every read
 * that lands from here on started after the answer and wins, whatever it says. A sign-out took the
 * session's job with it.
 */
async function keepRefundOutcome(
  client: QueryClient,
  requestId: string,
  generation: number,
  outcome: Cancellation["refund_status"],
): Promise<void> {
  const queryKey = customerJobQueryKey(requestId, generation);
  await client.cancelQueries({ queryKey, exact: true });
  const job = client.getQueryData<CustomerJob>(queryKey);
  if (!job?.cancellation) return;
  if (REFUND_RANK[outcome] <= REFUND_RANK[job.cancellation.refund_status]) return;
  client.setQueryData<CustomerJob>(queryKey, {
    ...job,
    cancellation: { ...job.cancellation, refund_status: outcome },
  });
}

/**
 * Cancels the job: one Idempotency-Key per screen, sent again with every retry, so a double tap or
 * a retry after a lost answer cancels once (the API answers with the cancellation as it is). The
 * preview's fee goes along as `expected_fee_cents`: if the cost changed since (the pro set off),
 * nothing happens and the API says so. Never an amount the phone made. A plain call, not a
 * mutation: a mutation keeps its variables, the note here, in the app-wide MutationCache. The job
 * takes the refund's outcome (`keepRefundOutcome`), then it, its preview and the lists that show it
 * are read again. Pinned to the session it was asked in.
 */
export async function cancelJob(
  client: QueryClient,
  cancel: { jobId: string; requestId: string; body: CancelBody; idempotencyKey: string },
  generation: number,
): Promise<Cancellation> {
  const answer = await apiPost("/v1/jobs/{job_id}/cancel", cancel.body, {
    auth: true,
    generation,
    idempotencyKey: cancel.idempotencyKey,
    params: { job_id: cancel.jobId },
  });
  await keepRefundOutcome(client, cancel.requestId, generation, answer.refund_status);
  if (!isCurrentGeneration(generation)) return answer;
  void client.invalidateQueries({ queryKey: cancelPreviewKey(cancel.jobId, generation) });
  refreshCustomerJob(client, cancel.requestId, generation);
  void invalidateMyRequests(client);
  return answer;
}

/**
 * Why a cancel did not go, as the screen says it. `null`: the session ended and the signed-out
 * handling takes over. `feeChanged`: the cost moved since the preview (the pro set off): the
 * screen reads it again. `closed`: the job cannot be cancelled now: the screen reads it again and
 * shows why. `rateLimited`: the API asked to wait (429): the same cancel goes again later.
 */
export type CancelFailure =
  "offline" | "feeChanged" | "closed" | "invalid" | "rateLimited" | "failed";

export function cancelFailureOf(error: unknown): CancelFailure | null {
  if (error instanceof SessionExpiredError) return null;
  if (error instanceof NetworkError) return "offline";
  if (isRateLimited(error)) return "rateLimited";
  if (error instanceof ApiError) {
    if (error.status === 409) return error.code === "cancel_fee_changed" ? "feeChanged" : "closed";
    if (error.status === 422) return "invalid";
  }
  return "failed";
}

/**
 * The pro cancels their job (`POST /v1/pros/me/jobs/{id}/cancel`): the customer never pays a fee,
 * whatever the job's step (the API refunds the whole payment). One Idempotency-Key per screen,
 * sent again with every retry, as for the customer. The answer is the cancellation, not the job:
 * the job and the pro's lists are read again. Pinned to the session it was asked in.
 */
export async function cancelProJob(
  client: QueryClient,
  cancel: { jobId: string; body: ProCancelBody; idempotencyKey: string },
  generation: number,
): Promise<ProCancellation> {
  const answer = await apiPost("/v1/pros/me/jobs/{job_id}/cancel", cancel.body, {
    auth: true,
    generation,
    idempotencyKey: cancel.idempotencyKey,
    params: { job_id: cancel.jobId },
  });
  refreshJob(client, cancel.jobId, generation);
  return answer;
}

/**
 * Why the pro's cancel did not go, in the customer's words where they fit (no cost to change on
 * this side). `review`: the job's payment needs staff first (409 `cancel_needs_review`): trying
 * again will not help. `closed`: the job moved on (it started, the customer cancelled) or is no
 * longer the pro's (404): the screen reads it again.
 */
export type ProCancelFailure = Exclude<CancelFailure, "feeChanged"> | "review";

export function proCancelFailureOf(error: unknown): ProCancelFailure | null {
  if (refusalOf(error) === "needsReview") return "review";
  if (error instanceof ApiError && error.status === 404) return "closed";
  const why = cancelFailureOf(error);
  return why === "feeChanged" ? "closed" : why;
}
