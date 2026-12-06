import type { ApiSchema } from "@jack/shared";

/** An ongoing job as the lock screen shows it (#596): no name, address, arrival code or amount. */
export type JobLive = ApiSchema<"JobLiveOut">;

/**
 * The Live Activity's content (ActivityKit's ContentState, `JobActivityAttributes.swift`): the
 * same fields, under the same names, as the API's APNs updates (`LiveUpdate.as_content_state`),
 * so the widget draws one shape whether the app or APNs sent it. The widget words it itself
 * (stage label, "Arriving in 8 min") in the language the activity started in, from the app's
 * catalogs (`plugins/live-activity`), because an APNs update carries the stage, not the words.
 */
export type LiveActivityContent = {
  jobPublicCode: string;
  stage: JobLive["stage"];
  etaSeconds: number | null;
  distanceMeters: number | null;
  progress: number;
  updatedAt: string;
};

/** An activity running on this phone, as ActivityKit lists it. */
export type RunningActivity = { id: string; jobId: string; startedAt: number };

export type PushTokenEvent = { activityId: string; jobId: string; token: string };

/** The native side (`modules/live-activity`, iOS only); a fake stands in for it in tests. */
export interface LiveActivityNative {
  /** ActivityKit's `areActivitiesEnabled`: false when the user turned Live Activities off. */
  areActivitiesEnabled(): boolean;
  listActivities(): RunningActivity[];
  /** Starts an activity with push updates and returns its id; throws when ActivityKit refuses. */
  startActivity(
    jobId: string,
    language: string,
    startedAt: number,
    content: LiveActivityContent,
  ): string;
  updateActivity(id: string, content: LiveActivityContent): Promise<void>;
  endActivity(id: string): Promise<void>;
  addPushTokenListener(listener: (event: PushTokenEvent) => void): { remove(): void };
}

const HOUR_MS = 60 * 60 * 1000;
/**
 * ActivityKit ends an activity eight hours after it started, whatever the app does (its ended
 * presentation may stay on the lock screen up to four hours more); the app ends one it finds past
 * that age too.
 */
export const LIVE_ACTIVITY_MAX_AGE_MS = 8 * HOUR_MS;

/** The progress bar's share, from 0 to 1 whatever the live view says. */
export const progressOf = (progress: number): number => Math.min(Math.max(progress, 0), 1);

/** The live view as the activity's content: only the fields the lock screen may show. */
export const contentOf = (live: JobLive): LiveActivityContent => ({
  jobPublicCode: live.job_public_code,
  stage: live.stage,
  etaSeconds: live.eta_seconds,
  distanceMeters: live.distance_meters,
  progress: progressOf(live.progress),
  updatedAt: live.updated_at,
});

export type LiveActivities = ReturnType<typeof createLiveActivities>;

/**
 * The customer's Live Activities (#597): one per job, started at On my way, updated from the live
 * view, ended when the job leaves it. `native` is null where there is none (Android, a build
 * without the module): everything then does nothing. A native failure is swallowed: the activity
 * is an extra on the lock screen, never a reason for the app to fail.
 *
 * A job gets one activity in this process: a second call, an activity already running for it
 * (from before a restart), or one the user swiped away never makes another. A start ActivityKit
 * refused is tried again after `retryRefused` (at each return to the foreground). After `end`,
 * the job's activity is neither started nor updated again. `endAll` ends every activity with the
 * session they belong to, and the next session starts afresh.
 *
 * It is an external store for React (`subscribe`, `version`): each change it makes (a start, an
 * end, an activity found gone) is told to its subscribers, which read it again.
 */
export function createLiveActivities(native: LiveActivityNative | null, now = Date.now) {
  // The jobs that had an activity on this phone in this process: started here, or listed.
  const known = new Set<string>();
  const ended = new Set<string>();
  // Jobs whose start ActivityKit refused, until `retryRefused`.
  const refused = new Set<string>();
  // Activities `endAll` is ending, by id, with their job: hidden from readers (their session is
  // gone), and their job kept from starting again until ActivityKit has settled the end.
  const ending = new Map<string, string>();
  const isEnding = (jobId: string): boolean => [...ending.values()].includes(jobId);
  const listeners = new Set<() => void>();
  let version = 0;

  const changed = () => {
    version += 1;
    for (const listener of [...listeners]) listener();
  };
  const list = (): RunningActivity[] => {
    let activities: RunningActivity[];
    try {
      activities = (native?.listActivities() ?? []).filter((activity) => !ending.has(activity.id));
    } catch {
      return [];
    }
    for (const activity of activities) known.add(activity.jobId);
    return activities;
  };
  const runningOf = (jobId: string) => list().filter((activity) => activity.jobId === jobId);
  const enabled = (): boolean => {
    try {
      return native?.areActivitiesEnabled() ?? false;
    } catch {
      return false;
    }
  };
  const mayStart = (jobId: string): boolean =>
    !known.has(jobId) && !ended.has(jobId) && !refused.has(jobId) && !isEnding(jobId);

  const end = async (jobId: string): Promise<void> => {
    if (!ended.has(jobId)) {
      ended.add(jobId);
      changed();
    }
    if (native === null) return;
    await Promise.all(
      runningOf(jobId).map((activity) => native.endActivity(activity.id).catch(() => undefined)),
    );
  };

  return {
    /** Calls `listener` after each change; returns the unsubscribe. */
    subscribe(listener: () => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },

    /** A number that changes with each change, for `useSyncExternalStore`. */
    version: (): number => version,

    /** Whether this phone can show an activity now (the user can turn them off in Settings). */
    enabled,

    /** Whether `start` would still start the job's activity. */
    mayStart,

    /** Whether an activity of the job is on this phone. */
    isRunning(jobId: string): boolean {
      return runningOf(jobId).length > 0;
    },

    /** The job of an activity on this phone and not ended (one from before a restart included). */
    runningJobId(): string | null {
      return list().find((activity) => !ended.has(activity.jobId))?.jobId ?? null;
    },

    /**
     * Starts the job's activity with `live`; true when it started. Never two for one job: one
     * already running is kept (`list` records it). A refusal is recorded apart, for `retryRefused`.
     */
    start(jobId: string, language: string, live: JobLive): boolean {
      if (native === null || !mayStart(jobId) || !enabled()) return false;
      try {
        if (runningOf(jobId).length > 0) return false;
        native.startActivity(jobId, language, now(), contentOf(live));
        known.add(jobId);
        return true;
      } catch {
        refused.add(jobId);
        return false;
      } finally {
        changed();
      }
    },

    /** Lets the jobs whose start ActivityKit refused try once more. */
    retryRefused(): void {
      if (refused.size === 0) return;
      refused.clear();
      changed();
    },

    /** Shows `live` on the job's activity; false when none runs (ended, or swiped away). */
    async update(jobId: string, live: JobLive): Promise<boolean> {
      if (native === null || ended.has(jobId)) return false;
      const running = runningOf(jobId);
      if (running.length === 0) {
        changed();
        return false;
      }
      const content = contentOf(live);
      await Promise.all(
        running.map((activity) =>
          native.updateActivity(activity.id, content).catch(() => undefined),
        ),
      );
      return true;
    },

    /** Ends the job's activity; nothing of it is started or updated afterwards. */
    end,

    /** Calls `listener` with each push token ActivityKit gives an activity (a new one replaces). */
    onPushToken(listener: (event: PushTokenEvent) => void): { remove(): void } {
      return native?.addPushTokenListener(listener) ?? { remove: () => undefined };
    },

    /**
     * Ends every activity on this phone, at once for its readers, and forgets this process's jobs:
     * the session they belong to is gone (a sign-out, another account signing in). Each job stays
     * kept from starting until ActivityKit has settled its activity's end, so the next session
     * never puts a second one beside it; its readers are told then. An end that failed leaves the
     * activity on the lock screen, listed again: the next session finds it (and updates or ends
     * it) instead of starting another.
     */
    async endAll(): Promise<void> {
      const shown = list();
      known.clear();
      ended.clear();
      refused.clear();
      for (const activity of shown) ending.set(activity.id, activity.jobId);
      changed();
      if (native === null) return;
      await Promise.all(
        shown.map((activity) =>
          native
            .endActivity(activity.id)
            .catch(() => undefined)
            .finally(() => {
              ending.delete(activity.id);
              changed();
            }),
        ),
      );
    },

    /** Ends the activities past `LIVE_ACTIVITY_MAX_AGE_MS`. */
    async endExpired(): Promise<void> {
      const cutoff = now() - LIVE_ACTIVITY_MAX_AGE_MS;
      const expired = new Set(
        list()
          .filter((activity) => activity.startedAt <= cutoff)
          .map((activity) => activity.jobId),
      );
      await Promise.all([...expired].map(end));
    },
  };
}
