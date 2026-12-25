import type { JobPhoto } from "../AfterPhotos";
import type {
  JobLive,
  LiveActivityContent,
  LiveActivityNative,
  PushTokenEvent,
  RunningActivity,
} from "../liveActivity";
import type { CustomerJob } from "../phase";

/** 2026-10-28 14:00 UTC, the clock the shared helpers freeze; fixture times are relative to it. */
export const NOW = Date.parse("2026-10-28T14:00:00Z");
const MINUTE_MS = 60_000;
export const at = (minutes: number) => new Date(NOW + minutes * MINUTE_MS).toISOString();

/** An after photo whose signed URL is good for an hour unless the test says otherwise. */
export const afterPhoto = (n: number, overrides: Partial<JobPhoto> = {}): JobPhoto => ({
  id: `00000000-0000-4000-8000-00000000066${n}`,
  content_type: "image/jpeg",
  url: `https://media.example.test/after-${n}.jpg`,
  expires_at: at(60),
  ...overrides,
});

/** The customer's job, finished by Dan 10 minutes ago: it confirms itself in 47 h 50 min. */
export const customerJob = (overrides: Partial<CustomerJob> = {}): CustomerJob => ({
  id: "6f1c2a40-0000-4000-8000-000000000660",
  status: "completed",
  customer_status: "customerStatus.completed",
  scheduled_start_at: at(-120),
  pro: {
    id: "00000000-0000-4000-8000-000000000202",
    name: "Dan K.",
    rating_avg: "4.80",
    jobs_count: 12,
    years_of_experience: 8,
    verified: true,
  },
  eta_at: null,
  arrival_code: null,
  confirm_by: at(48 * 60 - 10),
  timeline: [
    { type: "created", status: "scheduled", at: at(-180) },
    { type: "status_changed", status: "completed", at: at(-10) },
  ],
  amount_cents: 18_000,
  tax_cents: 1_485,
  customer_total_cents: 19_485,
  photos: { before: [], after: [afterPhoto(1), afterPhoto(2)], pending: 0 },
  unread_messages: 0,
  ...overrides,
});

/** The same job once confirmed: no deadline any more. */
export const confirmedJob = (overrides: Partial<CustomerJob> = {}): CustomerJob =>
  customerJob({
    status: "confirmed",
    customer_status: "customerStatus.confirmed",
    confirm_by: null,
    ...overrides,
  });

/** The live view of a job on the way (#596): 8 minutes and 3.2 km left, a quarter of the way. */
export const liveView = (overrides: Partial<JobLive> = {}): JobLive => ({
  job_public_code: "JFI-7K2Q",
  stage: "on_the_way",
  eta_seconds: 480,
  distance_meters: 3200,
  progress: 0.25,
  updated_at: at(0),
  ...overrides,
});

/**
 * ActivityKit as the app sees it (`LiveActivityNative`), in memory: started activities run until
 * ended, `enabled` is the user's Live Activities setting, `emitToken` hands out a push token.
 */
export function fakeLiveActivities({ enabled = true, running = [] as RunningActivity[] } = {}) {
  const listeners = new Set<(event: PushTokenEvent) => void>();
  let count = 0;
  const state = { enabled, activities: [...running] };
  const native = {
    areActivitiesEnabled: jest.fn(() => state.enabled),
    listActivities: jest.fn(() => [...state.activities]),
    startActivity: jest.fn(
      (jobId: string, _language: string, startedAt: number, _content: LiveActivityContent) => {
        count += 1;
        const id = `activity-${count}`;
        state.activities.push({ id, jobId, startedAt });
        return id;
      },
    ),
    updateActivity: jest.fn((_id: string, _content: LiveActivityContent) => Promise.resolve()),
    endActivity: jest.fn((id: string) => {
      state.activities = state.activities.filter((activity) => activity.id !== id);
      return Promise.resolve();
    }),
    addPushTokenListener: jest.fn((listener: (event: PushTokenEvent) => void) => {
      listeners.add(listener);
      return { remove: () => listeners.delete(listener) };
    }),
  } satisfies LiveActivityNative;
  return {
    native,
    state,
    /** The user swipes the activity away: ActivityKit lists it no more. */
    dismiss: (id: string) => {
      state.activities = state.activities.filter((activity) => activity.id !== id);
    },
    emitToken: (event: PushTokenEvent) => listeners.forEach((listener) => listener(event)),
  };
}

/**
 * Everything a tree draws or only a screen reader says, in order: texts, labels, hints, values and
 * actions, each once. Compared whole, so a sentence added beside the right one fails (#919).
 */
export const said = (tree: unknown): string[] => [
  // Badges end in a space of their own, so Android never clips them.
  ...new Set(spokenIn(tree).map((text) => text.trim())),
];

function spokenIn(node: unknown): string[] {
  if (typeof node === "string") return [node];
  if (Array.isArray(node)) return node.flatMap(spokenIn);
  if (!node) return [];
  const { props, children } = node as { props: Record<string, never>; children: unknown };
  const { accessibilityLabel, accessibilityHint, accessibilityValue, accessibilityActions } = props;
  const actions = (accessibilityActions ?? []) as { label?: string }[];
  const value = (accessibilityValue as { text?: string } | undefined)?.text;
  const spoken = [accessibilityLabel, accessibilityHint, value, ...actions.map((a) => a.label)];
  return [...spoken.filter((text) => typeof text === "string"), ...spokenIn(children)] as string[];
}
