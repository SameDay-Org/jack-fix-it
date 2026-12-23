import "@/i18n";

import { waitFor } from "@testing-library/react-native";
import * as Location from "expo-location";
import * as TaskManager from "expo-task-manager";
import { AppState } from "react-native";

import { ApiError, apiPut, NetworkError, SessionExpiredError } from "@/api";
import { tokens } from "@/theme";

import { deferred } from "../../../../api/__tests__/helpers";
import { arrived, JOB_ID, jobN, NOW, onTheWay, proJob, working } from "../../__tests__/helpers";
import type { ProJob } from "../../phase";
import {
  followJob,
  hasEnded,
  otherChoices,
  mayShare,
  shareJob,
  SHARING_TASK,
  sharedJobId,
  startSharing,
  subscribeSharing,
  unshare,
} from "../sender";

import {
  consoleText,
  deliver,
  fix,
  LAT,
  LNG,
  permission,
  resetLocation,
  starts,
  stops,
} from "./helpers";

jest.mock("@/api", () => ({
  ...jest.requireActual("../../__tests__/helpers").apiMock(),
  apiPut: jest.fn(),
}));
// The permission and the location task (the helpers' `resetLocation` gives them their behavior).
jest.mock("expo-location", () => ({
  getForegroundPermissionsAsync: jest.fn(),
  requestForegroundPermissionsAsync: jest.fn(),
  hasServicesEnabledAsync: jest.fn(),
  enableNetworkProviderAsync: jest.fn(),
  startLocationUpdatesAsync: jest.fn(),
  stopLocationUpdatesAsync: jest.fn(),
  hasStartedLocationUpdatesAsync: jest.fn(),
  Accuracy: { Balanced: 3, High: 4 },
}));
jest.mock("expo-task-manager", () => ({ defineTask: jest.fn() }));
jest.mock("../config", () => ({
  ...jest.requireActual("../config"),
  sharingConfig: { enabled: true, intervalMs: 10_000 },
}));

const { mockSession, mockSignOut } = jest.requireMock<{
  mockSession: { generation: number };
  mockSignOut: () => void;
}>("@/api");

const PING = "/v1/jobs/{job_id}/pro-location";
const SECOND = 1000;
const OTHER_JOB = jobN(7, { status: "on_the_way" }).id;

let now = NOW;
const at = (ms: number) => {
  now = NOW + ms;
};
const pings = () => jest.mocked(apiPut).mock.calls;
/** The body of the nth ping. */
const sent = (index: number) => pings()[index]?.[1];

let task: ReturnType<typeof resetLocation>;

beforeEach(async () => {
  // Whatever an earlier test left shared ends with its session, as a sign-out ends it.
  mockSignOut();
  mockSession.generation = 1;
  task = resetLocation("granted");
  jest.mocked(apiPut).mockReset().mockResolvedValue(undefined);
  now = NOW;
  jest.spyOn(Date, "now").mockImplementation(() => now);
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("the location task", () => {
  it("is defined once, at import, under one name", () => {
    expect(jest.mocked(TaskManager.defineTask).mock.calls.map(([name]) => name)).toEqual([
      SHARING_TASK,
    ]);
  });

  it("starts every 10 s at balanced accuracy, moving or not, with the notification and the indicator", async () => {
    await shareJob(JOB_ID, 1);

    expect(Location.startLocationUpdatesAsync).toHaveBeenCalledTimes(1);
    expect(Location.startLocationUpdatesAsync).toHaveBeenCalledWith(SHARING_TASK, {
      accuracy: Location.Accuracy.Balanced,
      timeInterval: 10_000,
      distanceInterval: 0,
      showsBackgroundLocationIndicator: true,
      pausesUpdatesAutomatically: false,
      foregroundService: {
        notificationTitle: "Sharing your location",
        notificationBody: "Only while you're on the way. You can stop it on the job's screen.",
        notificationColor: tokens.colors["navy-900"],
        killServiceOnDestroy: true,
      },
    });
    // It reads the permission; it never asks for it.
    expect(Location.requestForegroundPermissionsAsync).not.toHaveBeenCalled();
    expect(sharedJobId()).toBe(JOB_ID);
  });

  it("sends each fix with the job id, for the session that started it: the newest of a batch", async () => {
    await shareJob(JOB_ID, 1);
    await deliver([fix(NOW - 3 * SECOND, { latitude: 1, longitude: 2 }), fix(NOW - SECOND)]);

    expect(pings()).toEqual([
      [
        PING,
        {
          lat: LAT,
          lng: LNG,
          accuracy_m: 25,
          heading_deg: 90,
          recorded_at: new Date(NOW - SECOND).toISOString(),
        },
        { auth: true, generation: 1, params: { job_id: JOB_ID }, signal: expect.any(AbortSignal) },
      ],
    ]);
  });

  it.each([
    ["an unknown accuracy and heading (iOS reports -1)", { accuracy: null, heading: -1 }],
    ["an accuracy past the API's range", { accuracy: 20_000, heading: Number.NaN }],
  ])("leaves out %s", async (_case, coords) => {
    await shareJob(JOB_ID, 1);
    await deliver([fix(NOW, coords)]);

    expect(sent(0)).toEqual(expect.objectContaining({ accuracy_m: null, heading_deg: null }));
  });

  it("sends no sooner than the interval; a fix a little early still goes", async () => {
    await shareJob(JOB_ID, 1);
    await deliver([fix(NOW)]);
    at(5 * SECOND);
    await deliver([fix(NOW + 5 * SECOND)]);
    expect(pings()).toHaveLength(1);

    // The system's 10 s drift a little: 9.5 s later is the next ping, not the one after it.
    at(9.5 * SECOND);
    await deliver([fix(NOW + 9.5 * SECOND)]);
    expect(pings()).toHaveLength(2);
    at(12 * SECOND);
    await deliver([fix(NOW + 12 * SECOND)]);
    expect(pings()).toHaveLength(2);
  });

  // #597: the customer's Live Activity follows the pro, so the position must not stop with the app.
  it("keeps sending the on-the-way job's position while the app is in the background", async () => {
    const before = AppState.currentState;
    await shareJob(JOB_ID, 1);
    Object.defineProperty(AppState, "currentState", { value: "background", configurable: true });
    try {
      await deliver([fix(NOW)]);
      at(10 * SECOND);
      await deliver([fix(NOW + 10 * SECOND)]);
      at(20 * SECOND);
      await deliver([fix(NOW + 20 * SECOND)]);

      expect(pings()).toHaveLength(3);
      [0, 10, 20].forEach((seconds, index) =>
        expect(sent(index)).toEqual(
          expect.objectContaining({ recorded_at: new Date(NOW + seconds * SECOND).toISOString() }),
        ),
      );
      expect(pings().every(([, , options]) => options?.params?.job_id === JOB_ID)).toBe(true);
      expect(stops()).toBe(0);
      expect(sharedJobId()).toBe(JOB_ID);
    } finally {
      Object.defineProperty(AppState, "currentState", { value: before, configurable: true });
    }
  });

  it("never sends a second ping while one is on its way", async () => {
    const slow = deferred<undefined>();
    jest.mocked(apiPut).mockReturnValueOnce(slow.promise);
    await shareJob(JOB_ID, 1);
    const first = deliver([fix(NOW)]);
    at(20 * SECOND);
    await deliver([fix(NOW + 20 * SECOND)]);
    expect(pings()).toHaveLength(1);

    slow.resolve(undefined);
    await first;
    at(30 * SECOND);
    await deliver([fix(NOW + 30 * SECOND)]);
    expect(pings()).toHaveLength(2);
  });

  it.each([
    ["offline", new NetworkError(false, new Error("down"))],
    ["a timeout", new NetworkError(true, new Error("slow"))],
    ["too many pings (429)", new ApiError(429, "rate_limited")],
    ["positions unavailable (503)", new ApiError(503, "location_unavailable")],
    ["a fix the API found too old (422)", new ApiError(422, "validation_error")],
    ["an access token the client could not use (401)", new ApiError(401, "invalid_token")],
  ])(
    "drops a ping that failed (%s): no retry, no backlog, and sharing goes on",
    async (_c, error) => {
      jest.mocked(apiPut).mockRejectedValueOnce(error);
      await shareJob(JOB_ID, 1);
      await deliver([fix(NOW - SECOND, { latitude: 1 })]);
      expect(pings()).toHaveLength(1);

      // Nothing is sent again by itself, and a fix inside the interval is dropped too.
      at(5 * SECOND);
      await deliver([fix(NOW + 5 * SECOND, { latitude: 2 })]);
      expect(pings()).toHaveLength(1);

      // The next one carries the newest fix only: the failed one is gone.
      at(10 * SECOND);
      await deliver([fix(NOW + 10 * SECOND, { latitude: 3 })]);
      expect(pings()).toHaveLength(2);
      expect(sent(1)).toEqual(expect.objectContaining({ lat: 3 }));
      expect(task.running).toBe(true);
      expect(stops()).toBe(0);
    },
  );

  it.each([
    ["not on the way any more (409 not_on_the_way)", new ApiError(409, "not_on_the_way")],
    ["not this pro's job (403)", new ApiError(403, "forbidden")],
    ["a job that is gone (404)", new ApiError(404, "not_found")],
  ])("stops when the API refuses: %s, and never shares that job again", async (_c, error) => {
    jest.mocked(apiPut).mockRejectedValueOnce(error);
    await shareJob(JOB_ID, 1);
    await deliver([fix(NOW)]);

    expect(stops()).toBe(1);
    expect(task.running).toBe(false);
    expect(sharedJobId()).toBeNull();

    // The screen under a stale list asks again: nothing starts for that job.
    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(1);
    at(10 * SECOND);
    await deliver([fix(NOW + 10 * SECOND)]);
    expect(pings()).toHaveLength(1);
  });

  it("stops at a sign-out on its own, before any fix comes, and a fix after it sends nothing", async () => {
    await shareJob(JOB_ID, 1);
    mockSignOut();

    await waitFor(() => expect(stops()).toBe(1));
    expect(task.running).toBe(false);
    await deliver([fix(NOW)]);
    expect(pings()).toHaveLength(0);
  });

  it("never sends for a session that is over, even before its stop has run", async () => {
    await shareJob(JOB_ID, 1);
    mockSession.generation = 2; // the session moved on; its sign-out work has not run yet

    await deliver([fix(NOW)]);
    expect(pings()).toHaveLength(0);
    expect(task.running).toBe(false);
  });

  it("a session the server ended during a ping stops sharing, and the next session can share the job", async () => {
    const answer = deferred<undefined>();
    jest.mocked(apiPut).mockReturnValueOnce(answer.promise);
    await shareJob(JOB_ID, 1);
    const ping = deliver([fix(NOW)]);
    mockSignOut(); // the refresh the ping needed was refused: the session ends under it
    answer.reject(new SessionExpiredError("expired"));
    await ping;
    await waitFor(() => expect(task.running).toBe(false));

    // Signed in again (the generation the sign-out moved to), the pro shares the job again.
    await shareJob(JOB_ID, 2);
    expect(task.running).toBe(true);
    expect(sharedJobId()).toBe(JOB_ID);
  });

  it("a refusal that lands after a sign-out leaves the job to the next session", async () => {
    const answer = deferred<undefined>();
    jest.mocked(apiPut).mockReturnValueOnce(answer.promise);
    await shareJob(JOB_ID, 1);
    const ping = deliver([fix(NOW)]);
    mockSignOut();
    answer.reject(new ApiError(409, "not_on_the_way"));
    await ping;

    await shareJob(JOB_ID, 2);
    expect(sharedJobId()).toBe(JOB_ID);
  });

  it("never starts a job the pro did not choose, whatever the permission allows", async () => {
    await startSharing(JOB_ID, 1);
    expect(starts()).toBe(0);
    expect(mayShare(JOB_ID)).toBe(false);

    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(1);
    expect(mayShare(JOB_ID)).toBe(true);
  });

  it("with the phone's location off it starts nothing; switched on, the next start shares", async () => {
    task.on = false;
    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(0);
    expect(sharedJobId()).toBeNull();

    task.on = true;
    await startSharing(JOB_ID, 1);
    expect(starts()).toBe(1);
  });

  it("forgets the pro's choices at a sign-out", async () => {
    await shareJob(JOB_ID, 1);
    mockSignOut();
    expect(mayShare(JOB_ID)).toBe(false);
  });

  it("a job that left the way while its start was under way does not start", async () => {
    resetLocation("granted");
    const permissionRead = deferred<ReturnType<typeof permission>>();
    jest.mocked(Location.getForegroundPermissionsAsync).mockReturnValueOnce(permissionRead.promise);
    const start = shareJob(JOB_ID, 1);
    // The start is reading the permission when the job leaves the way; its stop waits behind it.
    await waitFor(() => expect(Location.getForegroundPermissionsAsync).toHaveBeenCalled());
    const ending = followJob(arrived());
    permissionRead.resolve(permission("granted"));
    await start;
    await ending;
    expect(starts()).toBe(0);
  });

  it("starts nothing for a session that is over", async () => {
    mockSession.generation = 2;
    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(0);
    expect(mayShare(JOB_ID)).toBe(false);
  });

  it("stops a task the system restored on its own (a relaunch): nothing is shared in memory", async () => {
    task.running = true;
    await deliver([fix(NOW)]);

    expect(pings()).toHaveLength(0);
    expect(stops()).toBe(1);
  });

  it("starts one task for a job however often it is asked, and another job takes its place", async () => {
    await shareJob(JOB_ID, 1);
    await shareJob(JOB_ID, 1);
    await Promise.all([shareJob(JOB_ID, 1), shareJob(JOB_ID, 1)]);
    expect(starts()).toBe(1);

    await shareJob(OTHER_JOB, 1);
    expect(starts()).toBe(2);
    const names = jest.mocked(Location.startLocationUpdatesAsync).mock.calls.map(([name]) => name);
    expect(new Set(names)).toEqual(new Set([SHARING_TASK]));
    await deliver([fix(NOW)]);
    expect(pings()[0][2]).toEqual(expect.objectContaining({ params: { job_id: OTHER_JOB } }));
  });

  it("a refusal for the job shared before leaves the job shared now running", async () => {
    const answer = deferred<undefined>();
    jest.mocked(apiPut).mockReturnValueOnce(answer.promise);
    await shareJob(JOB_ID, 1);
    const ping = deliver([fix(NOW)]);
    // The pro goes on the way to another job while the first job's ping is out.
    await shareJob(OTHER_JOB, 1);

    answer.reject(new ApiError(409, "not_on_the_way"));
    await ping;
    expect(stops()).toBe(0);
    expect(task.running).toBe(true);
    expect(sharedJobId()).toBe(OTHER_JOB);
  });

  it("starts again for the same job when the system stopped the task", async () => {
    await shareJob(JOB_ID, 1);
    task.running = false;
    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(2);
  });

  it("without the permission it starts nothing, and asks nothing", async () => {
    resetLocation("askable");
    await shareJob(JOB_ID, 1);
    resetLocation("blocked");
    await shareJob(JOB_ID, 1);

    expect(starts()).toBe(0);
    expect(Location.requestForegroundPermissionsAsync).not.toHaveBeenCalled();
  });

  it("a start the system refuses leaves nothing shared, and the next one tries again", async () => {
    jest.mocked(Location.startLocationUpdatesAsync).mockRejectedValueOnce(new Error("background"));
    await shareJob(JOB_ID, 1);
    expect(sharedJobId()).toBeNull();

    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(2);
    expect(sharedJobId()).toBe(JOB_ID);
  });

  it("an error from the system sends nothing and stops nothing", async () => {
    await shareJob(JOB_ID, 1);
    await deliver([fix(NOW)], { code: 0, message: "kCLErrorLocationUnknown" });

    expect(pings()).toHaveLength(0);
    expect(task.running).toBe(true);
  });
});

describe("followJob: the app saw the job as it is now", () => {
  const cancelled = proJob({ status: "cancelled" });
  it.each<[string, ProJob]>([
    ["checked in", arrived()],
    ["working", working()],
    ["cancelled", cancelled],
  ])("%s: sharing stops and the job is never shared again", async (_c, job) => {
    await shareJob(JOB_ID, 1);
    await followJob(job);

    expect(stops()).toBe(1);
    await shareJob(JOB_ID, 1);
    expect(starts()).toBe(1);
  });

  it.each<[string, ProJob]>([
    ["scheduled", proJob()],
    ["on the way", onTheWay()],
    ["locked", onTheWay({ arrival_code_locked: true })],
  ])("%s: sharing goes on", async (_c, job) => {
    await shareJob(JOB_ID, 1);
    await followJob(job);
    expect(stops()).toBe(0);
  });

  it("another job past the way leaves this one shared", async () => {
    await shareJob(JOB_ID, 1);
    await followJob(jobN(7, { status: "cancelled" }));
    expect(stops()).toBe(0);
  });
});

describe("unshare: the pro stopped sharing (#841)", () => {
  /** The signal the nth ping was sent with: the way to call it off. */
  const signalOf = (index: number) => (pings()[index]?.[2] as { signal: AbortSignal }).signal;
  const cancelled = () =>
    Object.assign(new Error("The request was cancelled"), { name: "AbortError" });

  it("ends sharing at once: the task stops, the choice is gone, a fix after it sends nothing", async () => {
    await shareJob(JOB_ID, 1);
    await deliver([fix(NOW)]);
    expect(pings()).toHaveLength(1);

    const stopped = unshare();
    // Before the system has stopped anything, nothing is shared any more.
    expect(sharedJobId()).toBeNull();
    expect(mayShare(JOB_ID)).toBe(false);
    await stopped;

    expect(stops()).toBe(1);
    expect(task.running).toBe(false);
    at(60 * SECOND);
    await deliver([fix(now)]);
    expect(pings()).toHaveLength(1);
    // Stopped by the pro, not ended by the job: it can be shared again.
    expect(hasEnded(JOB_ID)).toBe(false);
  });

  it("a second stop is a no-op", async () => {
    await shareJob(JOB_ID, 1);
    await unshare();
    const changed = jest.fn();
    const unsubscribe = subscribeSharing(changed);

    await unshare();

    expect(stops()).toBe(1);
    expect(changed).not.toHaveBeenCalled();
    expect(sharedJobId()).toBeNull();
    unsubscribe();
  });

  it("calls off the ping on its way", async () => {
    const answer = deferred<undefined>();
    jest.mocked(apiPut).mockReturnValueOnce(answer.promise);
    await shareJob(JOB_ID, 1);
    const ping = deliver([fix(NOW)]);
    await waitFor(() => expect(pings()).toHaveLength(1));
    expect(signalOf(0).aborted).toBe(false);

    const stopped = unshare();
    expect(signalOf(0).aborted).toBe(true);

    // The API layer ends a cancelled request this way; nothing else follows from it.
    answer.reject(cancelled());
    await ping;
    await stopped;
    expect(stops()).toBe(1);
    expect(hasEnded(JOB_ID)).toBe(false);
  });

  it("takes back every choice: another job on the way does not start in its place", async () => {
    await shareJob(OTHER_JOB, 1);
    await shareJob(JOB_ID, 1);
    expect(sharedJobId()).toBe(JOB_ID);

    await unshare();

    expect(mayShare(JOB_ID)).toBe(false);
    expect(mayShare(OTHER_JOB)).toBe(false);
    // The app back in front reads the jobs again: neither starts.
    await startSharing(OTHER_JOB, 1);
    await startSharing(JOB_ID, 1);
    expect(starts()).toBe(2);
    expect(task.running).toBe(false);
  });

  it("counts the other jobs whose choice a stop takes back: chosen, and still on the way", async () => {
    await shareJob(OTHER_JOB, 1);
    expect(otherChoices(OTHER_JOB)).toBe(0);
    expect(otherChoices(JOB_ID)).toBe(1);

    // The second one takes the first one's place in the task; both stay chosen.
    await shareJob(JOB_ID, 1);
    expect(sharedJobId()).toBe(JOB_ID);
    expect(otherChoices(JOB_ID)).toBe(1);
    expect(otherChoices(OTHER_JOB)).toBe(1);

    // One that left the way has no choice left to take back.
    await followJob(jobN(7, { status: "cancelled" }));
    expect(otherChoices(JOB_ID)).toBe(0);

    await unshare();
    expect(otherChoices(OTHER_JOB)).toBe(0);
  });

  it("tells who listens when a job is chosen, even one that cannot start yet", async () => {
    await shareJob(JOB_ID, 1);
    // The phone's location goes off: the next choice starts nothing, and the first stays shared.
    jest.mocked(Location.hasServicesEnabledAsync).mockResolvedValue(false);
    const told = jest.fn();
    const stopListening = subscribeSharing(told);

    await shareJob(OTHER_JOB, 1);
    expect(sharedJobId()).toBe(JOB_ID);
    expect(starts()).toBe(1);
    expect(told).toHaveBeenCalledTimes(1);
    expect(otherChoices(JOB_ID)).toBe(1);

    // The same choice again is no news.
    await shareJob(OTHER_JOB, 1);
    expect(told).toHaveBeenCalledTimes(1);
    stopListening();
  });

  it("a stop while the start is still under way ends the task once it has started", async () => {
    const started = deferred<undefined>();
    jest.mocked(Location.startLocationUpdatesAsync).mockImplementationOnce(async () => {
      await started.promise;
      task.running = true;
    });
    const sharing = shareJob(JOB_ID, 1);
    await waitFor(() => expect(sharedJobId()).toBe(JOB_ID));

    const stopped = unshare();
    expect(sharedJobId()).toBeNull();
    started.resolve(undefined);
    await sharing;
    await stopped;

    expect(task.running).toBe(false);
    expect(stops()).toBe(1);
    expect(sharedJobId()).toBeNull();
  });

  it("stopped, nothing starts it again but the pro's own choice", async () => {
    await shareJob(JOB_ID, 1);
    await unshare();
    // The app back in front, the jobs list read again: they start only what the pro chose.
    await startSharing(JOB_ID, 1);
    expect(starts()).toBe(1);

    await shareJob(JOB_ID, 1);

    expect(starts()).toBe(2);
    expect(sharedJobId()).toBe(JOB_ID);
    await deliver([fix(NOW)]);
    expect(pings()).toHaveLength(1);
  });

  it("killed and relaunched after a stop: nothing resumes", async () => {
    await shareJob(JOB_ID, 1);
    await unshare();
    // What the system keeps across a kill is the task, and the stop ended it.
    expect(task.running).toBe(false);

    // The relaunched app: this module again, from nothing. Jest hands a module loaded in
    // isolation the mocks made outside it, so the system is as the stop left it (the permission
    // granted, no task), and what the new module registers with it is taken back at the end.
    const api = jest.requireMock<{ onSignOut: (listener: () => void) => () => void }>("@/api");
    const registered = jest.spyOn(api, "onSignOut");
    const defined = jest.mocked(TaskManager.defineTask).mock.calls;
    try {
      await jest.isolateModulesAsync(async () => {
        const relaunched = jest.requireActual<typeof import("../sender")>("../sender");
        expect(relaunched.shareJob).not.toBe(shareJob);
        expect(defined).toHaveLength(2);

        expect(relaunched.sharedJobId()).toBeNull();
        expect(relaunched.mayShare(JOB_ID)).toBe(false);
        // In front again with the job still on the way: only what the pro chose starts.
        await relaunched.startSharing(JOB_ID, 1);
        expect(starts()).toBe(1);
        // And a fix the system delivered all the same would send nothing.
        await defined[1]?.[1]({
          data: { locations: [fix(NOW)] },
          error: null,
          executionInfo: { eventId: "event", taskName: SHARING_TASK },
        });
        expect(pings()).toHaveLength(0);
      });
    } finally {
      registered.mock.results.forEach(({ value }) => (value as () => void)());
      defined.length = 1;
    }
  });

  it("a sign-out still stops what the pro shared again after a stop", async () => {
    await shareJob(JOB_ID, 1);
    await unshare();
    await shareJob(JOB_ID, 1);
    expect(task.running).toBe(true);

    mockSignOut();

    await waitFor(() => expect(stops()).toBe(2));
    expect(task.running).toBe(false);
    expect(mayShare(JOB_ID)).toBe(false);
  });
});

it("never writes a coordinate to the console, whatever happens", async () => {
  const spies = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
    jest.spyOn(console, level),
  );
  const failures = [
    new NetworkError(false, new Error("down")),
    new ApiError(422, "validation_error"),
    new ApiError(409, "not_on_the_way"),
  ];
  await shareJob(JOB_ID, 1);
  for (const [index, failure] of failures.entries()) {
    jest.mocked(apiPut).mockRejectedValueOnce(failure);
    at(index * 10 * SECOND);
    await deliver([fix(now)]);
  }
  await deliver([fix(now)], { code: 1, message: "denied" });

  expect(pings()).toHaveLength(3);
  const written = consoleText(spies);
  expect(written).not.toContain(String(LAT));
  expect(written).not.toContain(String(LNG));
  expect(written).not.toContain("26.11");
});
