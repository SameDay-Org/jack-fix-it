import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, useSessionGeneration } from "@/api";
// By its path: the notifications barrel is for screens.
import { registeredPushToken } from "@/features/notifications/pushToken";
import { activeLanguage } from "@/i18n";

import {
  customerJobQueryOptions,
  keepLiveActivityToken,
  useActiveJob,
  useInForeground,
  useJobLive,
} from "./api";
import { createLiveActivities, type JobLive, type LiveActivities } from "./liveActivity";
import { liveActivityNative } from "./liveActivityNative";
import { jobPhase, type JobPhase } from "./phase";

const liveActivities = createLiveActivities(liveActivityNative);

/** Phases past the live view: confirmed, cancelled, in a dispute. */
const OVER: ReadonlySet<JobPhase> = new Set(["done", "cancelled", "attention"]);

/** The live view refused: not the customer's job (403, 404) or no longer under way (409). */
const ENDING_STATUSES: readonly number[] = [403, 404, 409];
const isEnding = (error: unknown): boolean =>
  error instanceof ApiError && ENDING_STATUSES.includes(error.status);

/** A failure worth sending the token again for: the network, the server, a rate limit. */
const isPassing = (error: unknown): boolean =>
  !(error instanceof ApiError) || error.status >= 500 || error.status === 429;

/** A job and the request it belongs to. */
type Watch = { jobId: string; requestId: string };

/**
 * Keeps the customer's iPhone Live Activity in step with their ongoing job (#597):
 *
 * - **Start**: once the job is on the way (the pro tapped On my way, not checked in yet), with the
 *   first live view, in the app's language; never twice for one job (`createLiveActivities`).
 * - **Update**: each live view while the app is in the foreground (`useJobLive`); in the
 *   background the API's APNs updates take over, through the activity's push token, kept on the
 *   API with this device's push token (sent again at the next live view after a failure).
 * - **End**: when the job leaves the live view: confirmed or cancelled here (its cached answer
 *   says so at once), or the API refuses the live view (409 once it is no longer under way, from
 *   anywhere); and past eight hours, at each return to the foreground.
 *
 * Off when the phone shows no activities (Android, Live Activities turned off): nothing is asked
 * for and nothing shows, and the job screen works as before.
 */
export function useJobLiveActivity(activities: LiveActivities = liveActivities): void {
  const { active } = useActiveJob();
  const generation = useSessionGeneration();
  const foreground = useInForeground();
  // Rendered again at each change of the activities (a start, an end, one found gone), and read
  // at each render: Live Activities can be turned off in Settings while the app is away.
  useSyncExternalStore(activities.subscribe, activities.version, activities.version);
  const enabled = activities.enabled();
  const runningJobId = enabled ? activities.runningJobId() : null;

  // The request of the job last seen active: a confirmed or cancelled job leaves `active`, and its
  // cached answer, under that request, is what says so.
  const [seen, setSeen] = useState<Watch | null>(null);
  if (active !== null && (seen?.jobId !== active.job.id || seen.requestId !== active.requestId)) {
    setSeen({ jobId: active.job.id, requestId: active.requestId });
  }

  // On mount and each return to the foreground: the activities past eight hours ended.
  useEffect(() => {
    if (foreground) void activities.endExpired();
  }, [activities, foreground]);

  const job = active?.job ?? null;
  const candidate =
    enabled && job !== null && jobPhase(job) === "onTheWay" && activities.mayStart(job.id)
      ? job
      : null;
  const jobId = runningJobId ?? candidate?.id ?? null;
  const live = useJobLive(jobId);

  // Push tokens: the latest of each job's activity until the API keeps it.
  const pending = useRef(new Map<string, string>());
  const flushTokens = useCallback(async () => {
    const pushToken = registeredPushToken(generation);
    if (pushToken === null) return;
    for (const [tokenJobId, token] of [...pending.current]) {
      try {
        await keepLiveActivityToken(tokenJobId, pushToken, token, generation);
        if (pending.current.get(tokenJobId) === token) pending.current.delete(tokenJobId);
      } catch (error) {
        if (!isPassing(error) && pending.current.get(tokenJobId) === token) {
          pending.current.delete(tokenJobId);
        }
      }
    }
  }, [generation]);
  useEffect(() => {
    const subscription = activities.onPushToken((event) => {
      pending.current.set(event.jobId, event.token);
      void flushTokens();
    });
    return () => subscription.remove();
  }, [activities, flushTokens]);

  // Each new live view: the activity started with the first, shown on it after.
  const shown = useRef<JobLive | null>(null);
  useEffect(() => {
    const data = live.data;
    if (data === undefined || jobId === null || shown.current === data) return;
    shown.current = data;
    if (runningJobId === jobId) void activities.update(jobId, data);
    else activities.start(jobId, activeLanguage(), data);
    void flushTokens();
  }, [activities, flushTokens, jobId, live.data, runningJobId]);

  // The job left the live view here (confirmed, cancelled): its cached answer says so at once.
  const watchedRequestId = seen !== null && seen.jobId === runningJobId ? seen.requestId : null;
  const { data: watchedJob } = useQuery({
    ...customerJobQueryOptions(watchedRequestId ?? "", generation),
    enabled: false,
  });
  useEffect(() => {
    if (runningJobId === null || watchedJob?.id !== runningJobId) return;
    if (OVER.has(jobPhase(watchedJob))) void activities.end(runningJobId);
  }, [activities, runningJobId, watchedJob]);

  // The API refused the live view: the job is no longer under way, or not this customer's.
  useEffect(() => {
    if (jobId !== null && isEnding(live.error)) void activities.end(jobId);
  }, [activities, jobId, live.error]);
}

/** Whether this build has the Live Activity module: iPhone builds made since #597. */
export const liveActivitiesAvailable = liveActivityNative !== null;

/** The customer's Live Activity kept in step with their ongoing job (#597); draws nothing. */
export function JobLiveActivity() {
  useJobLiveActivity();
  return null;
}
