import { requireOptionalNativeModule, type EventSubscription } from "expo";

import type {
  LiveActivityContent,
  LiveActivityNative,
  PushTokenEvent,
  RunningActivity,
} from "./liveActivity";

/** `modules/live-activity/apple/LiveActivityModule.swift`, as JavaScript sees it. */
type LiveActivityModule = {
  areActivitiesEnabled(): boolean;
  listActivities(): RunningActivity[];
  startActivity(
    jobId: string,
    language: string,
    startedAt: number,
    content: LiveActivityContent,
  ): string;
  updateActivity(id: string, content: LiveActivityContent): Promise<void>;
  endActivity(id: string): Promise<void>;
  addListener(event: "onPushToken", listener: (event: PushTokenEvent) => void): EventSubscription;
};

/**
 * The iPhone's ActivityKit (#597), or null where the module is not in the build: Android (the
 * module is Apple-only), and a dev build made before it. A change to the module needs a new dev
 * build.
 */
function load(): LiveActivityNative | null {
  const module = requireOptionalNativeModule<LiveActivityModule>("LiveActivity");
  if (module === null) return null;
  return {
    areActivitiesEnabled: () => module.areActivitiesEnabled(),
    listActivities: () => module.listActivities(),
    startActivity: (jobId, language, startedAt, content) =>
      module.startActivity(jobId, language, startedAt, content),
    updateActivity: (id, content) => module.updateActivity(id, content),
    endActivity: (id) => module.endActivity(id),
    addPushTokenListener: (listener) => module.addListener("onPushToken", listener),
  };
}

export const liveActivityNative: LiveActivityNative | null = load();
