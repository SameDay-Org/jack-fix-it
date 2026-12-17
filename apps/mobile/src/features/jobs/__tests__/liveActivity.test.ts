import { readFileSync } from "fs";
import { join } from "path";

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";

import { deferred } from "../../../api/__tests__/helpers";
import {
  contentOf,
  createLiveActivities,
  LIVE_ACTIVITY_MAX_AGE_MS,
  progressOf,
  type JobLive,
} from "../liveActivity";
import { METERS_PER_MILE, WHOLE_MILES_FROM } from "../map/tracking";

import { customerJob, fakeLiveActivities, liveView, NOW } from "./helpers";

const JOB = "6f1c2a40-0000-4000-8000-000000000597";
const OTHER_JOB = "6f1c2a40-0000-4000-8000-000000000598";
const now = () => NOW;
const MINUTE_MS = 60_000;
const MOBILE_ROOT = join(__dirname, "../../../..");

describe("liveActivity.start", () => {
  it("is idempotent per job: a second start, or one after a restart, makes no second activity", () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);

    expect(activities.start(JOB, "en", liveView())).toBe(true);
    expect(activities.start(JOB, "en", liveView({ progress: 0.3 }))).toBe(false);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.state.activities).toHaveLength(1);

    // The app was restarted: the activity from before is still on screen.
    const restarted = createLiveActivities(fake.native, now);
    expect(restarted.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(restarted.runningJobId()).toBe(JOB);
  });

  it("starts with the job, the app's language, the start time and the live view", () => {
    const fake = fakeLiveActivities();

    createLiveActivities(fake.native, now).start(JOB, "es", liveView());

    expect(fake.native.startActivity).toHaveBeenCalledWith(JOB, "es", NOW, {
      jobPublicCode: "JFI-7K2Q",
      stage: "on_the_way",
      etaSeconds: 480,
      distanceMeters: 3200,
      progress: 0.25,
      updatedAt: liveView().updated_at,
    });
  });

  it("does not start again after the user swiped the activity away", () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());

    fake.dismiss("activity-1");

    expect(activities.isRunning(JOB)).toBe(false);
    expect(activities.mayStart(JOB)).toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
  });

  it("does not start again an activity from before a restart that the user swiped away", () => {
    const fake = fakeLiveActivities({ running: [{ id: "old", jobId: JOB, startedAt: NOW }] });
    const activities = createLiveActivities(fake.native, now);
    expect(activities.runningJobId()).toBe(JOB);

    fake.dismiss("old");

    expect(activities.runningJobId()).toBeNull();
    expect(activities.mayStart(JOB)).toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).not.toHaveBeenCalled();
  });

  it("records a refused start apart: the job starts at the retry, and once only", () => {
    const fake = fakeLiveActivities();
    fake.native.startActivity.mockImplementationOnce(() => {
      throw new Error("The app is not in the foreground");
    });
    const activities = createLiveActivities(fake.native, now);

    expect(activities.start(JOB, "en", liveView())).toBe(false);
    // Not tried again before the retry.
    expect(activities.mayStart(JOB)).toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);

    activities.retryRefused();
    expect(activities.mayStart(JOB)).toBe(true);
    expect(activities.start(JOB, "en", liveView())).toBe(true);

    activities.retryRefused();
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(2);
    expect(fake.state.activities).toHaveLength(1);
  });

  it("swallows ActivityKit's refusal: no activity, no error", () => {
    const fake = fakeLiveActivities();
    fake.native.startActivity.mockImplementationOnce(() => {
      throw new Error("Maximum number of activities");
    });

    expect(createLiveActivities(fake.native, now).start(JOB, "en", liveView())).toBe(false);
  });
});

describe("no activity when activities disabled", () => {
  it("starts nothing while ActivityKit's areActivitiesEnabled is false", () => {
    const fake = fakeLiveActivities({ enabled: false });
    const activities = createLiveActivities(fake.native, now);

    expect(activities.enabled()).toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).not.toHaveBeenCalled();
    // Turned on in Settings later: the job can still get its activity.
    expect(activities.mayStart(JOB)).toBe(true);
  });

  it("does nothing without the native module (Android, an older build)", async () => {
    const activities = createLiveActivities(null, now);

    expect(activities.enabled()).toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    await expect(activities.update(JOB, liveView())).resolves.toBe(false);
    await expect(activities.end(JOB)).resolves.toBeUndefined();
    expect(activities.runningJobId()).toBeNull();
    expect(() => activities.onPushToken(jest.fn()).remove()).not.toThrow();
  });
});

describe("liveActivity.update", () => {
  it("maps stage, progress and eta_seconds to the payload", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());

    const running = await activities.update(
      JOB,
      liveView({ stage: "arrived", progress: 0.5, eta_seconds: 60, distance_meters: 40 }),
    );

    expect(running).toBe(true);
    expect(fake.native.updateActivity).toHaveBeenCalledWith("activity-1", {
      jobPublicCode: "JFI-7K2Q",
      stage: "arrived",
      etaSeconds: 60,
      distanceMeters: 40,
      progress: 0.5,
      updatedAt: liveView().updated_at,
    });
  });

  it("sends a null ETA as null: the widget words it with the fallback copy", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());

    await activities.update(JOB, liveView({ eta_seconds: null, distance_meters: null }));

    expect(fake.native.updateActivity).toHaveBeenLastCalledWith(
      "activity-1",
      expect.objectContaining({ stage: "on_the_way", etaSeconds: null, distanceMeters: null }),
    );
    // The widget's fallback line, in both languages (plugins/live-activity writes it into Swift).
    expect(en.liveActivity.etaUnknown).toBe("Your pro is on the way");
    expect(es.liveActivity.etaUnknown).toBe("Tu profesional va en camino");
    expect(en.liveActivity.eta).toBe("Arriving in {{minutes}} min");
  });

  it("reports an activity no longer running (swiped away) and touches no other job's", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());
    fake.dismiss("activity-1");

    await expect(activities.update(JOB, liveView())).resolves.toBe(false);
    await expect(activities.update(OTHER_JOB, liveView())).resolves.toBe(false);
    expect(fake.native.updateActivity).not.toHaveBeenCalled();
  });
});

describe("liveActivity.end", () => {
  it("ends the job's activity, and nothing of it is started or updated after", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());

    await activities.end(JOB);

    expect(fake.native.endActivity).toHaveBeenCalledWith("activity-1");
    expect(fake.state.activities).toEqual([]);

    // No call after end: neither a late live view nor a new start reaches ActivityKit.
    fake.native.startActivity.mockClear();
    await expect(activities.update(JOB, liveView({ stage: "working" }))).resolves.toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.updateActivity).not.toHaveBeenCalled();
    expect(fake.native.startActivity).not.toHaveBeenCalled();
  });

  it("endAll ends every activity with the session, at once for its readers", () => {
    const fake = fakeLiveActivities({
      running: [{ id: "earlier", jobId: OTHER_JOB, startedAt: NOW }],
    });
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());
    const listener = jest.fn();
    activities.subscribe(listener);
    // ActivityKit is still ending one of them when the readers look.
    fake.native.endActivity.mockImplementationOnce(() => new Promise<void>(() => undefined));

    void activities.endAll();

    expect(listener).toHaveBeenCalledTimes(1);
    expect(activities.runningJobId()).toBeNull();
    expect(fake.native.endActivity).toHaveBeenCalledWith("earlier");
    expect(fake.native.endActivity).toHaveBeenCalledWith("activity-1");
  });

  // #659 review round 2: the same customer signs back in while ActivityKit is still ending.
  it("keeps the job from starting again until ActivityKit has ended the last session's activity", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());
    const nativeEnd = deferred<void>();
    fake.native.endActivity.mockImplementationOnce((id: string) =>
      nativeEnd.promise.then(() => fake.dismiss(id)),
    );
    const listener = jest.fn();
    activities.subscribe(listener);

    const ending = activities.endAll();
    // The next session's start, while the old activity is still on the lock screen.
    expect(activities.mayStart(JOB)).toBe(false);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.state.activities).toHaveLength(1);

    nativeEnd.resolve();
    await ending;

    // Told when the job is free again; then it starts, once.
    expect(listener).toHaveBeenCalledTimes(2);
    expect(activities.mayStart(JOB)).toBe(true);
    expect(activities.start(JOB, "en", liveView())).toBe(true);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(2);
    expect(fake.state.activities).toHaveLength(1);
  });

  it("starts no second activity when ActivityKit fails to end the last session's", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    activities.start(JOB, "en", liveView());
    fake.native.endActivity.mockImplementationOnce(() =>
      Promise.reject(new Error("ActivityKit could not end it")),
    );
    const listener = jest.fn();
    activities.subscribe(listener);

    await activities.endAll();

    // Still on the lock screen: the next session finds it (and updates or ends it), never a twin.
    expect(listener).toHaveBeenCalledTimes(2);
    expect(activities.runningJobId()).toBe(JOB);
    expect(activities.start(JOB, "en", liveView())).toBe(false);
    expect(fake.native.startActivity).toHaveBeenCalledTimes(1);
    expect(fake.state.activities).toHaveLength(1);
  });

  it("ends activities eight hours after they started, at the latest", async () => {
    const fake = fakeLiveActivities({
      running: [
        { id: "old", jobId: JOB, startedAt: NOW - LIVE_ACTIVITY_MAX_AGE_MS },
        { id: "recent", jobId: OTHER_JOB, startedAt: NOW - LIVE_ACTIVITY_MAX_AGE_MS + MINUTE_MS },
      ],
    });

    await createLiveActivities(fake.native, now).endExpired();

    expect(fake.native.endActivity).toHaveBeenCalledTimes(1);
    expect(fake.native.endActivity).toHaveBeenCalledWith("old");
    expect(LIVE_ACTIVITY_MAX_AGE_MS).toBe(8 * 60 * MINUTE_MS);
  });
});

describe("liveActivity as a store for React", () => {
  it("tells its subscribers of a start, an end and an activity found gone, until they leave", async () => {
    const fake = fakeLiveActivities();
    const activities = createLiveActivities(fake.native, now);
    const listener = jest.fn();
    const unsubscribe = activities.subscribe(listener);
    const first = activities.version();

    activities.start(JOB, "en", liveView());
    expect(listener).toHaveBeenCalledTimes(1);
    expect(activities.version()).not.toBe(first);

    // The activity of another job was swiped away: an update finds it gone.
    activities.start(OTHER_JOB, "en", liveView());
    fake.dismiss("activity-2");
    await activities.update(OTHER_JOB, liveView());
    expect(listener).toHaveBeenCalledTimes(3);

    // Ended at once for its readers, before ActivityKit has finished ending it.
    fake.native.endActivity.mockImplementationOnce(() => new Promise<void>(() => undefined));
    void activities.end(JOB);
    expect(listener).toHaveBeenCalledTimes(4);
    expect(activities.runningJobId()).toBeNull();

    unsubscribe();
    await activities.end(OTHER_JOB);
    expect(listener).toHaveBeenCalledTimes(4);
  });
});

describe("payload has no personal data", () => {
  // What the customer's job knows that the lock screen must never show.
  const job = customerJob({ arrival_code: "0427" });
  const PERSONAL = [
    job.pro.name ?? "",
    "Dan",
    "12 Oak Street",
    "0427",
    String(job.customer_total_cents),
    "194.85",
  ];

  it("the activity's content holds the live view's six fields, never a name, address, code or amount", () => {
    // A live view as a later API might send it, with more than the lock screen may show.
    const padded = {
      ...liveView(),
      pro_name: job.pro.name,
      address: "12 Oak Street",
      arrival_code: "0427",
      customer_total_cents: job.customer_total_cents,
      amount: "194.85",
    } as JobLive;

    const content = contentOf(padded);

    expect(Object.keys(content).sort()).toEqual([
      "distanceMeters",
      "etaSeconds",
      "jobPublicCode",
      "progress",
      "stage",
      "updatedAt",
    ]);
    const text = JSON.stringify(content);
    for (const value of PERSONAL) expect(text).not.toContain(value);
  });

  it("the widget's words take no value but the minutes and the miles, in both languages", () => {
    for (const catalog of [en.liveActivity, es.liveActivity]) {
      const words = JSON.stringify(catalog);
      const placeholders = new Set(words.match(/\{\{\s*\w+\s*\}\}/g) ?? []);
      expect([...placeholders]).toEqual(["{{minutes}}", "{{miles}}"]);
      for (const value of PERSONAL) expect(words).not.toContain(value);
    }
  });

  it("keeps the progress bar's share from 0 to 1", () => {
    expect(progressOf(0)).toBe(0);
    expect(progressOf(0.37)).toBe(0.37);
    expect(progressOf(1)).toBe(1);
    expect(progressOf(-0.2)).toBe(0);
    expect(progressOf(1.4)).toBe(1);
    expect(contentOf(liveView({ progress: 1.4 })).progress).toBe(1);
    expect(contentOf(liveView({ progress: -0.2 })).progress).toBe(0);
  });

  it("the widget writes the distance in the live map's miles, from the distance it is sent", () => {
    const widget = readFileSync(
      join(MOBILE_ROOT, "targets/job-live/JobLiveActivityWidget.swift"),
      "utf8",
    );
    const constant = (name: string) =>
      Number(new RegExp(`static let ${name} = ([\\d.]+)`).exec(widget)?.[1]);

    expect(constant("metersPerMile")).toBe(METERS_PER_MILE);
    expect(constant("wholeMilesFrom")).toBe(WHOLE_MILES_FROM);
    expect(widget).toContain("let meters = state.distanceMeters");
    expect(widget).toContain('words["distance"]');
    expect(en.liveActivity.distance).toBe("{{miles}} mi away");
    expect(es.liveActivity.distance).toBe("a {{miles}} mi");
  });

  it("the Swift state and attributes carry these fields alone, the same in app and widget", () => {
    const widget = readFileSync(
      join(MOBILE_ROOT, "targets/job-live/JobActivityAttributes.swift"),
      "utf8",
    );
    const app = readFileSync(
      join(MOBILE_ROOT, "modules/live-activity/apple/JobActivityAttributes.swift"),
      "utf8",
    );
    const fields = [...widget.matchAll(/^\s*var (\w+):/gm)].map((match) => match[1]);

    expect(app).toBe(widget);
    expect(fields).toEqual([
      ...Object.keys(contentOf(liveView())),
      "jobId",
      "language",
      "startedAt",
    ]);
  });
});
