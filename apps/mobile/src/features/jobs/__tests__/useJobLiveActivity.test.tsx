import { act, screen } from "@testing-library/react-native";
import type { QueryClient } from "@tanstack/react-query";
import { AppState, type AppStateStatus, type NativeEventSubscription } from "react-native";

import { ApiError, apiGet, apiPost, NetworkError, onSignOut } from "@/api";
import { registeredPushToken } from "@/features/notifications/pushToken";

import { deferred } from "../../../api/__tests__/helpers";
import {
  fakeClock,
  newQueryClient,
  REQUEST_ID,
  renderWithQuery,
} from "../../quotes/__tests__/helpers";
import { customerJobQueryKey } from "../api";
import { jobsConfig, type AppVariant } from "../config";
import { JobScreen } from "../JobScreen";
import { createLiveActivities, type LiveActivities } from "../liveActivity";
import type { CustomerJob } from "../phase";
import { useJobLiveActivity } from "../useJobLiveActivity";

import { at, customerJob, fakeLiveActivities, liveView } from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../../api/errors"),
  apiGet: jest.fn(),
  apiPost: jest.fn(),
  isCurrentGeneration: (generation: number) => generation === 1,
  useSession: () => ({ status: "signedIn", user: { role: "customer" } }),
  useSessionGeneration: () => 1,
  sessionGeneration: () => 1,
  onSignOut: jest.fn(() => () => undefined),
}));
jest.mock("expo-router", () => jest.requireActual("../../quotes/__tests__/helpers").routerMock);
jest.mock("@/features/notifications/pushToken", () => ({ registeredPushToken: jest.fn() }));
// The build's variant (`extra.appVariant`), not the default one, so the body shows where it came from.
// Read at each use: a spread would copy the value once, when this factory runs.
let mockAppVariant: AppVariant | null = "preview";
jest.mock("../config", () =>
  Object.defineProperty(
    { ...jest.requireActual<Record<string, unknown>>("../config") },
    "appVariant",
    { get: () => mockAppVariant },
  ),
);
// The hook's own instance is replaced by a fake in each test.
jest.mock("../liveActivityNative", () => ({ liveActivityNative: null }));
// The job screen's surroundings, as its own suite sets them.
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock("../map/config", () => ({
  liveMapConfig: { accessToken: null, pollMs: 10_000, staleMs: 60_000 },
}));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const REQUESTS_PATH = "/v1/requests";
const JOB_PATH = "/v1/requests/{request_id}/job";
const LIVE_PATH = "/v1/jobs/{job_id}/live";
const TOKEN_PATH = "/v1/jobs/{job_id}/live/token";
const PUSH_TOKEN = "ExponentPushToken[device-597]";
const ACTIVITY_TOKEN = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90";
// The token ActivityKit gave before rotating it to ACTIVITY_TOKEN.
const OLD_ACTIVITY_TOKEN = "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0";
const ACCEPTED = [{ id: REQUEST_ID, status: "accepted" }];

const job = (overrides: Partial<CustomerJob>): CustomerJob =>
  customerJob({
    confirm_by: null,
    timeline: [
      { type: "created", status: "scheduled", at: at(-120) },
      { type: "status_changed", status: "on_the_way", at: at(-5) },
    ],
    ...overrides,
  });
const ON_THE_WAY = job({ status: "on_the_way", eta_at: at(12) });
const SCHEDULED = job({ status: "scheduled", scheduled_start_at: at(60) });
const WORKING = job({ status: "in_progress" });
const JOB_ID = ON_THE_WAY.id;

type Get = (path: string, options?: unknown) => Promise<unknown>;
const get = apiGet as unknown as jest.MockedFunction<Get>;
const post = apiPost as unknown as jest.MockedFunction<(...args: unknown[]) => Promise<unknown>>;
const api = {
  requests: ACCEPTED,
  job: ON_THE_WAY,
  live: (): Promise<unknown> => Promise.resolve(liveView()),
};
const SETTLE_STEPS = 4;
// The fake clock turns a zero timeout set while it ticks into 1 ms (Query's notifications are
// such timeouts): each settling step moves the clock by that much.
const TICK_MS = 1;
const liveCalls = () => get.mock.calls.filter(([path]) => path === LIVE_PATH).length;

function Harness({ activities }: { activities: LiveActivities }) {
  useJobLiveActivity(activities);
  return null;
}

const advance = (ms: number) =>
  act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });

/** Lets every answer in the chain land: the requests, the job, the live view, the effects. */
async function settled(): Promise<void> {
  for (let step = 0; step < SETTLE_STEPS; step += 1) await advance(TICK_MS);
}

/** One poll: the interval runs out, the live view is asked for, and its answer lands. */
async function poll(): Promise<void> {
  await advance(jobsConfig.pollMs);
  await settled();
}

async function mount(activities: LiveActivities, client: QueryClient = newQueryClient()) {
  await renderWithQuery(<Harness activities={activities} />, client);
  await settled();
  return client;
}

/** AppState listeners currently subscribed: a removed one is never called again. */
const appStateListeners = new Set<(state: AppStateStatus) => void>();
const ORIGINAL_STATE = Object.getOwnPropertyDescriptor(AppState, "currentState");
const setCurrentState = (state: AppStateStatus) =>
  Object.defineProperty(AppState, "currentState", {
    value: state,
    configurable: true,
    writable: true,
  });

/** The app moves to `state`, and what that sets off lands. */
async function moveApp(state: AppStateStatus): Promise<void> {
  await act(async () => {
    setCurrentState(state);
    appStateListeners.forEach((listener) => listener(state));
  });
  await settled();
}

/** The session's forget step (`onSignOut`), as a sign-out or another account's sign-in runs it. */
async function forgetSession(client: QueryClient): Promise<void> {
  const forget = jest.mocked(onSignOut).mock.calls.at(-1)?.[0];
  await act(async () => {
    client.clear();
    forget?.();
    await jest.advanceTimersByTimeAsync(0);
  });
  await settled();
}

beforeEach(() => {
  fakeClock();
  mockAppVariant = "preview";
  api.requests = ACCEPTED;
  api.job = ON_THE_WAY;
  api.live = () => Promise.resolve(liveView());
  appStateListeners.clear();
  setCurrentState("active");
  jest
    .mocked(AppState.addEventListener)
    .mockReset()
    .mockImplementation((_type, listener): NativeEventSubscription => {
      appStateListeners.add(listener);
      return {
        remove: () => {
          appStateListeners.delete(listener);
        },
      };
    });
  jest.mocked(onSignOut).mockClear();
  get.mockReset().mockImplementation((path) => {
    switch (path) {
      case REQUESTS_PATH:
        return Promise.resolve({ items: api.requests });
      case JOB_PATH:
        return Promise.resolve(api.job);
      case LIVE_PATH:
        return api.live();
      case "/v1/requests/{request_id}/quotes":
        return Promise.resolve({ items: [] });
      default:
        return Promise.reject(new ApiError(409, "cancel_not_allowed"));
    }
  });
  post.mockReset().mockResolvedValue(undefined);
  jest.mocked(registeredPushToken).mockReset().mockReturnValue(PUSH_TOKEN);
});

afterEach(() => {
  jest.useRealTimers();
  if (ORIGINAL_STATE) Object.defineProperty(AppState, "currentState", ORIGINAL_STATE);
});

describe("useJobLiveActivity", () => {
  it("starts one activity at On my way and shows each live view on it", async () => {
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));

    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.native.startActivity).toHaveBeenCalledWith(
      JOB_ID,
      "en",
      expect.any(Number),
      expect.objectContaining({ stage: "on_the_way", etaSeconds: 480, progress: 0.25 }),
    );

    api.live = () => Promise.resolve(liveView({ eta_seconds: 240, progress: 0.4 }));
    await poll();

    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.native.updateActivity).toHaveBeenCalledWith(
      "activity-1",
      expect.objectContaining({ etaSeconds: 240, progress: 0.4 }),
    );
  });

  it.each([
    ["scheduled", SCHEDULED],
    ["already working (no activity was started)", WORKING],
  ])("starts nothing and asks for no live view when the job is %s", async (_name, value) => {
    api.job = value;
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));
    await poll();

    expect(liveCalls()).toBe(0);
    expect(fake.native.startActivity).not.toHaveBeenCalled();
  });

  it.each([
    ["confirmed", "confirmed" as const],
    ["cancelled", "cancelled" as const],
  ])(
    "ends the activity when the job is %s here, then asks for nothing more",
    async (_n, status) => {
      const fake = fakeLiveActivities();
      const client = await mount(createLiveActivities(fake.native));
      expect(fake.state.activities).toHaveLength(1);

      await act(async () => {
        client.setQueryData(customerJobQueryKey(REQUEST_ID, 1), job({ status }));
        await jest.advanceTimersByTimeAsync(0);
      });

      expect(fake.native.endActivity).toHaveBeenCalledWith("activity-1");
      const asked = liveCalls();
      await poll();
      await poll();
      expect(liveCalls()).toBe(asked);
      expect(fake.native.updateActivity).not.toHaveBeenCalled();
    },
  );

  it("ends the activity when the API says the job is no longer under way (409)", async () => {
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));

    api.live = () => Promise.reject(new ApiError(409, "job_not_live"));
    await poll();

    expect(fake.native.endActivity).toHaveBeenCalledWith("activity-1");
    const asked = liveCalls();
    await poll();
    await poll();
    expect(liveCalls()).toBe(asked);
  });

  it("keeps the activity's push token on the API with this device's push token and the build's variant", async () => {
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));

    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });

    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith(
      TOKEN_PATH,
      {
        expo_push_token: PUSH_TOKEN,
        live_activity_token: ACTIVITY_TOKEN,
        app_variant: "preview",
      },
      { auth: true, generation: 1, params: { job_id: JOB_ID } },
    );
  });

  it("sends no token from a build that carries no variant", async () => {
    mockAppVariant = null;
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));

    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });
    await poll();

    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(post).not.toHaveBeenCalled();
  });

  it("sends the token again at the next live view after a network failure, not after a refusal", async () => {
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));
    jest.mocked(registeredPushToken).mockReturnValueOnce(null);

    // Not registered yet: kept for later.
    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });
    expect(post).not.toHaveBeenCalled();

    post.mockRejectedValueOnce(new NetworkError(false));
    api.live = () => Promise.resolve(liveView({ progress: 0.3 }));
    await poll();
    expect(post).toHaveBeenCalledTimes(1);

    post.mockRejectedValueOnce(new ApiError(404, "device_not_found"));
    api.live = () => Promise.resolve(liveView({ progress: 0.35 }));
    await poll();
    expect(post).toHaveBeenCalledTimes(2);

    api.live = () => Promise.resolve(liveView({ progress: 0.4 }));
    await poll();
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("no activity when activities disabled: nothing is asked for and the job screen renders", async () => {
    const fake = fakeLiveActivities({ enabled: false });
    const client = newQueryClient();
    await renderWithQuery(
      <>
        <Harness activities={createLiveActivities(fake.native)} />
        <JobScreen />
      </>,
      client,
    );
    await settled();

    expect(await screen.findByRole("header", { name: "Dan is on the way" })).toBeTruthy();
    await poll();
    expect(liveCalls()).toBe(0);
    expect(fake.native.startActivity).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // Blocker 1 (#659 review): the customer stays on Home while the pro taps On my way.
  it("starts the activity when a scheduled job moves to On my way, with no job screen open", async () => {
    api.job = SCHEDULED;
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));
    await poll();
    expect(fake.native.startActivity).not.toHaveBeenCalled();

    // The pro taps On my way on their own phone; nothing here is opened or refocused.
    api.job = ON_THE_WAY;
    await poll();
    await settled();

    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.native.startActivity).toHaveBeenCalledWith(
      JOB_ID,
      "en",
      expect.any(Number),
      expect.objectContaining({ stage: "on_the_way" }),
    );
  });

  // Blocker 2: a refused start is tried again at the next return to the foreground, once.
  it("tries a start ActivityKit refused again at the next return to the foreground", async () => {
    const fake = fakeLiveActivities();
    fake.native.startActivity.mockImplementationOnce(() => {
      throw new Error("Maximum number of activities");
    });
    await mount(createLiveActivities(fake.native));
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.state.activities).toHaveLength(0);

    // No retry loop while the app stays in the foreground.
    await poll();
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);

    await moveApp("background");
    await moveApp("active");
    await settled();

    expect(fake.native.startActivity).toHaveBeenCalledTimes(2);
    expect(fake.state.activities).toHaveLength(1);
    await moveApp("background");
    await moveApp("active");
    expect(fake.native.startActivity).toHaveBeenCalledTimes(2);
  });

  it("starts nothing from a live view that lands in the background, and starts at the return", async () => {
    const fake = fakeLiveActivities();
    const view = deferred<unknown>();
    api.live = () => view.promise;
    await mount(createLiveActivities(fake.native));
    expect(liveCalls()).toBe(1);

    await moveApp("background");
    await act(async () => {
      view.resolve(liveView());
      await jest.advanceTimersByTimeAsync(0);
    });
    await settled();
    expect(fake.native.startActivity).not.toHaveBeenCalled();

    api.live = () => Promise.resolve(liveView({ progress: 0.3 }));
    await moveApp("active");
    await settled();

    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.state.activities).toHaveLength(1);
  });

  // Blocker 3: ActivityKit rotates the token while the older one is still on its way.
  it("sends tokens one at a time, so the newest is the API's last write", async () => {
    const fake = fakeLiveActivities();
    await mount(createLiveActivities(fake.native));
    const older = deferred<undefined>();
    post.mockReturnValueOnce(older.promise);

    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: OLD_ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });
    // The rotated token waits for the older request.
    expect(post).toHaveBeenCalledTimes(1);

    await act(async () => {
      older.resolve(undefined);
      await jest.advanceTimersByTimeAsync(0);
    });
    await settled();

    expect(post.mock.calls.map(([, body]) => body)).toEqual([
      {
        expo_push_token: PUSH_TOKEN,
        live_activity_token: OLD_ACTIVITY_TOKEN,
        app_variant: "preview",
      },
      { expo_push_token: PUSH_TOKEN, live_activity_token: ACTIVITY_TOKEN, app_variant: "preview" },
    ]);
    // Kept by the API: nothing left to send at the next live view.
    await poll();
    expect(post).toHaveBeenCalledTimes(2);
  });

  // Blocker 4: the account's activity and its waiting tokens go with its session.
  it("ends the activity at sign-out, and sends none of the account's waiting tokens", async () => {
    const fake = fakeLiveActivities();
    const client = newQueryClient();
    const view = await renderWithQuery(
      <Harness activities={createLiveActivities(fake.native)} />,
      client,
    );
    await settled();
    jest.mocked(registeredPushToken).mockReturnValue(null);
    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });

    // Signed out, nothing of the account is asked for again; the signed-out shell then takes the
    // signed-in layout away.
    api.requests = [];
    await forgetSession(client);
    await view.unmount();
    jest.mocked(registeredPushToken).mockReturnValue(PUSH_TOKEN);
    await poll();

    expect(fake.native.endActivity).toHaveBeenCalledWith("activity-1");
    expect(fake.state.activities).toEqual([]);
    expect(post).not.toHaveBeenCalled();
  });

  it("ends the activity when another account signs in, and starts none for it", async () => {
    const fake = fakeLiveActivities();
    const client = await mount(createLiveActivities(fake.native));
    jest.mocked(registeredPushToken).mockReturnValue(null);
    await act(async () => {
      fake.emitToken({ activityId: "activity-1", jobId: JOB_ID, token: ACTIVITY_TOKEN });
      await jest.advanceTimersByTimeAsync(0);
    });

    // The new account has no request of its own; the layout stays mounted.
    api.requests = [];
    await forgetSession(client);
    jest.mocked(registeredPushToken).mockReturnValue(PUSH_TOKEN);
    await poll();

    expect(fake.native.endActivity).toHaveBeenCalledWith("activity-1");
    expect(fake.state.activities).toEqual([]);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(post).not.toHaveBeenCalled();
  });

  // #659 review round 2: signing out and back in while ActivityKit is still ending.
  it("gives the same customer signing back in one activity, once the last one has ended", async () => {
    const fake = fakeLiveActivities();
    const client = await mount(createLiveActivities(fake.native));
    const nativeEnd = deferred<void>();
    fake.native.endActivity.mockImplementationOnce((id: string) =>
      nativeEnd.promise.then(() => fake.dismiss(id)),
    );

    // Signed out, then the same customer signs back in: their job is still on the way.
    await forgetSession(client);
    await poll();
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.state.activities).toHaveLength(1);

    await act(async () => {
      nativeEnd.resolve();
      await jest.advanceTimersByTimeAsync(0);
    });
    await settled();
    await settled();

    expect(fake.native.startActivity).toHaveBeenCalledTimes(2);
    expect(fake.state.activities.map((activity) => activity.id)).toEqual(["activity-2"]);
  });

  it("keeps the activity through a remount (navigation is not a sign-out)", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native);
    const client = newQueryClient();
    const first = await renderWithQuery(<Harness activities={activities} />, client);
    await settled();
    await first.unmount();

    await mount(activities, client);
    api.live = () => Promise.resolve(liveView({ progress: 0.4 }));
    await poll();

    expect(fake.native.endActivity).not.toHaveBeenCalled();
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.native.updateActivity).toHaveBeenCalledWith(
      "activity-1",
      expect.objectContaining({ progress: 0.4 }),
    );
  });
});
