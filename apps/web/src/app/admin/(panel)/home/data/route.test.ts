import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, RedirectSignal, routeFetch, user } from "@/lib/test-helpers";

const { jar, asked } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  asked: { path: "/admin/home/data" },
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  // What src/proxy.ts tells the server about the request: the path that was asked for.
  headers: async () => new Headers({ "x-jfi-path": asked.path }),
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("@/lib/test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
    // As Next's own: an error the framework threw to leave (here, the redirect) goes on its way.
    unstable_rethrow: (error: unknown) => {
      if (error instanceof Signal) throw error;
    },
  };
});

import { answer, card, item } from "../../(home)/home-test-helpers";
import { ACCESS_TOKEN, me, requestsTo, signIn } from "../../support/support-test-helpers";

import { GET } from "./route";

const HOME = "/v1/admin/home";
const BOARD = answer([card("support_open", { items: [item("t1", { label: { topic: "job" } })] })]);
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

/** The API: who is signed in, and the board (with headers of its own, to see none passed on). */
function api(
  who: () => Response | Promise<Response> = () => me("agent"),
  board?: () => Response | Promise<Response>,
): void {
  const sent = { "Set-Cookie": "api=1", "X-Api-Probe": "1", "Cache-Control": "max-age=60" };
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": who,
      [HOME]: board ?? (() => Response.json(BOARD, { headers: sent })),
    }),
  );
}

const ask = (headers: Record<string, string> = { "Sec-Fetch-Site": "same-origin" }) =>
  GET(new Request("http://panel.test.invalid/admin/home/data", { headers }));

describe("the home board's data for the browser, GET /admin/home/data (#778)", () => {
  it("answers the board as JSON after one read with the staff member's own sign-in", async () => {
    api();
    const response = await ask();

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual(BOARD);
    const reads = requestsTo(fetchMock.mock.calls, HOME);
    expect(reads).toHaveLength(1);
    expect(new Headers(reads[0]?.init?.headers).get("Authorization")).toBe(
      `Bearer ${ACCESS_TOKEN}`,
    );
  });

  it("is never cached, and passes on no header of the API", async () => {
    api();
    const headers = Object.fromEntries((await ask()).headers);

    expect(headers).toEqual({
      "cache-control": "no-store",
      "content-type": "application/json",
      "x-content-type-options": "nosniff",
    });
  });

  it("never answers a token: not in the body, not in a header", async () => {
    api();
    const response = await ask();
    const sent = JSON.stringify([...response.headers]) + (await response.text());

    for (const secret of [ACCESS_TOKEN, "rt-support-probe", "Bearer", "jfi_"]) {
      expect(sent).not.toContain(secret);
    }
  });

  it("gives a signed-out request no data: it goes to the end of the session, the board unread", async () => {
    cookies.reset({});
    api();

    await expect(ask()).rejects.toMatchObject({
      url: "/admin/session/end?next=%2Fadmin%2Fhome%2Fdata",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("sends an expired access token through the one-time refresh, and back here", async () => {
    api(() => Response.json({ error: { code: "unauthorized" } }, { status: 401 }));

    const refused = await ask().catch((signal: unknown) => signal);
    expect(refused).toBeInstanceOf(RedirectSignal);
    expect(refused).toMatchObject({ url: "/admin/session/refresh?next=%2Fadmin%2Fhome%2Fdata" });
    expect(requestsTo(fetchMock.mock.calls, HOME)).toHaveLength(0);
  });

  it("gives someone who is not staff no data", async () => {
    api(() => me("customer"));

    await expect(ask()).rejects.toMatchObject({
      url: "/admin/session/end?next=%2Fadmin%2Fhome%2Fdata",
    });
    expect(requestsTo(fetchMock.mock.calls, HOME)).toHaveLength(0);
  });

  it("gives an account with a temporary password no data: it goes to the change of it (#857)", async () => {
    api(() => Response.json(user("agent", { password_change_required: true })));

    await expect(ask()).rejects.toMatchObject({ url: "/admin/change-password" });
    expect(requestsTo(fetchMock.mock.calls, HOME)).toHaveLength(0);
  });

  it("answers a request the browser sent from this site, or typed, or with no word on where from", async () => {
    api();
    const from: Record<string, string>[] = [
      { "Sec-Fetch-Site": "same-origin" },
      { "Sec-Fetch-Site": "none" },
      {},
    ];
    for (const headers of from) expect((await ask(headers)).status).toBe(200);

    // Without the session they carry, each gets the session's redirect, and no data.
    cookies.reset({});
    for (const headers of from) await expect(ask(headers)).rejects.toBeInstanceOf(RedirectSignal);
    expect(requestsTo(fetchMock.mock.calls, HOME)).toHaveLength(from.length);
  });

  it("refuses a request from another site before the session is looked at", async () => {
    api();
    for (const site of ["cross-site", "same-site"]) {
      const response = await ask({ "Sec-Fetch-Site": site });
      expect([response.status, await response.text()]).toEqual([403, ""]);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("answers the same fixed status when the API cannot say who is asking: the board unread", async () => {
    const failures = [
      () => Response.json({ error: { code: "internal" } }, { status: 500 }),
      () => Response.json({ error: { code: "busy" } }, { status: 503 }),
      () => Promise.reject(new Error("connect ETIMEDOUT 10.0.0.7:8000")),
    ];
    for (const who of failures) {
      api(who);
      const response = await ask();
      expect([response.status, await response.text()]).toEqual([502, ""]);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
    expect(requestsTo(fetchMock.mock.calls, HOME)).toHaveLength(0);
  });

  it("answers a fixed status with no body when the board cannot be read", async () => {
    const failures = [
      () => Response.json({ error: { code: "internal", message: "db is down" } }, { status: 500 }),
      () => Promise.reject(new Error("connect ECONNREFUSED 10.0.0.7:8000")),
    ];
    for (const board of failures) {
      api(undefined, board);
      const response = await ask();
      expect([response.status, await response.text()]).toEqual([502, ""]);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
  });
});
