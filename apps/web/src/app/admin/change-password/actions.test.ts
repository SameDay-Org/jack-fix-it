import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  auth,
  bound,
  FakeCookieJar,
  MARKER,
  RedirectSignal,
  routeFetch,
  SID,
  TOKENS,
  user,
} from "@/lib/test-helpers";

const { jar, incoming } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  incoming: { current: new Headers() },
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => incoming.current,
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

import { READER_COOKIE } from "@/lib/reader";
import { ACCESS_COOKIE, REFRESH_COOKIE, SESSION_COOKIE } from "@/lib/session";

import { changePassword } from "./actions";
import type { PasswordField, Refusal } from "./change";

const CHANGE = "/v1/auth/password/change";
/** The account the page was drawn for, whose session the cookies are. */
const ACCOUNT = user("agent").id;
/** What was typed: spaces and signs included, since a password is sent exactly as it is. */
const CURRENT = " temporary probe-4821 ";
const CHOSEN = "chosen+probe&7730 ñ ";
const TYPED = [CURRENT, CHOSEN, CURRENT.trim(), CHOSEN.trim()];
const SIGNED_IN = {
  [SESSION_COOKIE]: MARKER,
  [ACCESS_COOKIE]: bound("at-1"),
  [REFRESH_COOKIE]: bound("rt-1"),
};
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  cookies.reset(SIGNED_IN);
  incoming.current = new Headers();
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubEnv("REFRESH_TOKEN_TTL_SECONDS", "2592000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  fetchMock.mockReset();
});

const flagged = () => Response.json(user("agent", { password_change_required: true }));
type Answer = () => Response | Promise<Response>;
const refused =
  (status: number, error: Record<string, unknown>, headers?: Record<string, string>): Answer =>
  () =>
    Response.json({ error: { message: "the API's own words", ...error } }, { status, headers });
const silent =
  (failure: Error = new TypeError("fetch failed")): Answer =>
  () =>
    Promise.reject(failure);

/** The API: who is signed in, and what it answers to the change and to a refresh. */
function api(
  change: Answer = () => Response.json(auth("agent")),
  me: Answer = flagged,
  refresh: Answer = refused(401, { code: "invalid_token" }),
): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": me,
      [CHANGE]: change,
      "/v1/auth/refresh": refresh,
      "/v1/auth/logout": () => new Response(null, { status: 204 }),
    }),
  );
}

function form(typed: Partial<Record<PasswordField, string>> = {}): FormData {
  const data = new FormData();
  const all = { current_password: CURRENT, new_password: CHOSEN, repeat_password: CHOSEN };
  for (const [name, value] of Object.entries({ ...all, ...typed })) data.set(name, value);
  return data;
}

async function submit(data: FormData = form(), page = ACCOUNT) {
  try {
    return { state: await changePassword(page, data), redirectedTo: null };
  } catch (signal) {
    if (signal instanceof RedirectSignal) return { state: null, redirectedTo: signal.url };
    throw signal;
  }
}

function calledPaths(): string[] {
  return fetchMock.mock.calls.map(([input]) => new URL(String(input)).pathname);
}

describe("the change of a temporary password (#857)", () => {
  it("sends the two passwords exactly as typed, with this session, and nothing else", async () => {
    vi.stubEnv("WEB_SERVICE_KEY", "web-service-key-for-tests-0123456789abcdef");
    vi.stubEnv("CLIENT_IP_HEADER", "x-forwarded-for");
    incoming.current = new Headers({ "x-forwarded-for": "6.6.6.6, 203.0.113.9" });
    api();

    await submit();

    expect(calledPaths()).toEqual(["/v1/auth/me", CHANGE]);
    const [url, init] = fetchMock.mock.calls[1]!;
    expect(new URL(String(url)).search).toBe("");
    expect(init?.method).toBe("POST");
    expect(init?.cache).toBe("no-store");
    expect(JSON.parse(String(init?.body))).toEqual({
      current_password: CURRENT,
      new_password: CHOSEN,
    });
    // The API counts the tries by the visitor's address: this visitor's, not the web server's.
    const sent = new Headers(init?.headers);
    expect(sent.get("authorization")).toBe("Bearer at-1");
    expect(sent.get("x-jfi-client-ip")).toBe("203.0.113.9");
    expect(sent.get("x-jfi-web-key")).toBe("web-service-key-for-tests-0123456789abcdef");
  });

  it("stores the API's new session under a new id, and opens the panel's home", async () => {
    api();

    expect((await submit()).redirectedTo).toBe("/admin");

    const sid = cookies.get(SESSION_COOKIE)?.value.split(".")[0];
    expect(sid).toMatch(/^[0-9a-f-]{36}$/);
    expect(sid).not.toBe(SID); // another tab's page of the old login is no longer this one's
    expect(cookies.get(SESSION_COOKIE)?.value).toBe(`${sid}.${user("agent").id}`);
    expect(cookies.get(ACCESS_COOKIE)?.value).toBe(`${sid}.${TOKENS.access_token}`);
    expect(cookies.get(REFRESH_COOKIE)?.value).toBe(`${sid}.${TOKENS.refresh_token}`);
    // Another session also for the browser's router (#1017).
    expect(cookies.get(READER_COOKIE)?.value).toMatch(/^[\w-]{43}$/);
    // The API ended the old session itself.
    expect(calledPaths()).not.toContain("/v1/auth/logout");
  });

  it.each<[string, Partial<Record<PasswordField, string>>, Refusal["error"]]>([
    ["no current password", { current_password: "" }, "current_missing"],
    ["no new password", { new_password: "", repeat_password: "" }, "new_missing"],
    ["a new password not repeated", { repeat_password: "" }, "mismatch"],
    ["two new passwords", { repeat_password: `${CHOSEN}x` }, "mismatch"],
    ["a space more in the second one", { repeat_password: `${CHOSEN} ` }, "mismatch"],
  ])("asks the API nothing with %s", async (_, typed, error) => {
    api();

    expect((await submit(form(typed))).state).toEqual({ error, amount: null });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(cookies.sets).toEqual([]);
  });

  it("asks the API nothing with a form that is not this one's", async () => {
    const files = new FormData();
    for (const name of ["current_password", "new_password", "repeat_password"]) {
      files.set(name, new File(["x"], "x.txt"));
    }
    for (const data of [new FormData(), files]) {
      expect((await submit(data)).state).toEqual({ error: "current_missing", amount: null });
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each<[string, Answer, Refusal]>([
    [
      "a wrong or expired current password",
      refused(401, { code: "invalid_credentials" }),
      { error: "wrong_or_expired", amount: null },
    ],
    [
      "the same password again",
      refused(422, { code: "same_password" }),
      { error: "same", amount: null },
    ],
    [
      "a short one, with the API's own limit",
      refused(422, { code: "validation_error", min_length: 14 }),
      { error: "too_short", amount: 14 },
    ],
    [
      "a long one, with the API's own limit",
      refused(422, { code: "validation_error", max_length: 128 }),
      { error: "too_long", amount: 128 },
    ],
    [
      "a refusal without a limit",
      refused(422, { code: "validation_error" }),
      { error: "not_accepted", amount: null },
    ],
    [
      "too many tries, with the wait in minutes, rounded up",
      refused(429, { code: "rate_limited" }, { "Retry-After": "61" }),
      { error: "rate_limited_in", amount: 2 },
    ],
    [
      "too many tries, with a wait under a minute",
      refused(429, { code: "rate_limited" }, { "Retry-After": "7" }),
      { error: "rate_limited_in", amount: 1 },
    ],
    [
      "too many tries, without a wait",
      refused(429, { code: "rate_limited" }),
      { error: "rate_limited", amount: null },
    ],
    [
      "an API that is not well",
      refused(503, { code: "unavailable" }),
      { error: "unavailable", amount: null },
    ],
    // It may have saved it: never said as "not saved".
    ["an API that does not answer", silent(), { error: "unconfirmed", amount: null }],
    ["a 200 with no body", () => new Response(null), { error: "unconfirmed", amount: null }],
    ...[
      ["nothing in it", null],
      ["an empty object", {}],
      ["tokens for nobody", TOKENS],
      ["tokens for a person without an id", { ...TOKENS, user: {} }],
      ["a person and no tokens", { user: user("agent") }],
      ["no access token", { ...auth("agent"), access_token: undefined }],
      ["no refresh token", { ...auth("agent"), refresh_token: "" }],
    ].map(([what, body]): [string, Answer, Refusal] => [
      `a 200 with ${what as string}`,
      () => Response.json(body),
      { error: "unconfirmed", amount: null },
    ]),
    [
      "an API that is too late",
      silent(new DOMException("The operation timed out.", "TimeoutError")),
      { error: "unconfirmed", amount: null },
    ],
  ])("says %s, still signed in", async (_, answer, state) => {
    api(answer);

    // Exactly these two: what was typed never comes back.
    expect(await submit()).toEqual({ state, redirectedTo: null });
    expect(cookies.sets).toEqual([]);
    expect(cookies.deletes).toEqual([]);
  });

  it("answers in the form when the API cannot say who is asking: nothing is sent", async () => {
    for (const me of [refused(500, { code: "x" }), silent()]) {
      api(undefined, me);
      expect((await submit()).state).toEqual({ error: "unavailable", amount: null });
    }
    expect(calledPaths()).toEqual(["/v1/auth/me", "/v1/auth/me"]);
    expect(cookies.deletes).toEqual([]);
  });

  it.each<[string, Answer]>([
    ["429", refused(429, { code: "rate_limited" }, { "Retry-After": "2" })],
    ["503", refused(503, { code: "unavailable" })],
    ["no answer", silent()],
  ])(
    "and when it is too busy to renew the session (%s): never on another page",
    async (_, busy) => {
      // The access token's cookie has expired: the page was left open.
      cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-1") });
      api(undefined, undefined, busy);

      expect(await submit()).toEqual({
        state: { error: "unavailable", amount: null },
        redirectedTo: null,
      });
      expect(calledPaths()).toEqual(["/v1/auth/refresh"]);
      expect([...cookies.values.keys()].sort()).toEqual([REFRESH_COOKIE, SESSION_COOKIE].sort());
    },
  );

  it("changes nothing for another account than the page's, which is drawn again", async () => {
    // Signed in since, in another tab, with a temporary password too.
    api();

    const { redirectedTo } = await submit(form(), "9b0e6c1e-0000-4000-8000-00000000000a");
    expect(redirectedTo).toBe("/admin/change-password");
    expect(calledPaths()).toEqual(["/v1/auth/me"]);
    expect(cookies.sets).toEqual([]);
    expect(cookies.deletes).toEqual([]);
  });

  it.each(["invalid_credentials", "invalid_token"])(
    "never says that the password was wrong when the session ended meanwhile (%s): the sign-in does the talking (#887)",
    async (code) => {
      // Another change was saved while this one was out. It ended every session, and the API may
      // answer this one as it answers a wrong password.
      let over = false;
      const change = () => {
        over = true;
        return refused(401, { code })();
      };
      const me = () => (over ? refused(401, { code: "invalid_token" })() : flagged());
      api(change, me);

      expect(await submit()).toEqual({ state: null, redirectedTo: "/admin/login?ended=1" });
      expect([...cookies.values.keys()]).toEqual([]);
      expect(calledPaths().filter((path) => path === CHANGE)).toHaveLength(1);
    },
  );

  it("a token that expired on the way is renewed, and the press can be made again", async () => {
    let expired = false;
    const change = () => {
      expired = true;
      return refused(401, { code: "invalid_token" })();
    };
    const me = () => {
      if (!expired) return flagged();
      expired = false; // for the renewed one, asked for next
      return refused(401, { code: "invalid_token" })();
    };
    api(change, me, () => Response.json(auth("agent")));

    expect(await submit()).toEqual({
      state: { error: "unavailable", amount: null },
      redirectedTo: null,
    });
    expect(cookies.get(SESSION_COOKIE)?.value).toBe(MARKER);
    expect(cookies.get(ACCESS_COOKIE)?.value).toBe(bound(TOKENS.access_token));
  });

  it.each([
    ["is busy", refused(503, { code: "unavailable" })],
    ["does not answer", silent()],
  ])(
    "can't tell a wrong password from another change that was saved when the API then %s, and doesn't (#887)",
    async (_what, look) => {
      let asked = 0;
      api(refused(401, { code: "invalid_credentials" }), () =>
        (asked += 1) === 1 ? flagged() : look(),
      );

      expect((await submit()).state).toEqual({ error: "unconfirmed", amount: null });
      expect(asked).toBe(2);
      expect(cookies.deletes).toEqual([]);
    },
  );

  it("sends nothing for whoever is not to change it here", async () => {
    // Signed out: the sign-in. A password of their own, as the second of two tabs finds it once
    // the first one's is saved: the panel, and the session stays theirs.
    cookies.reset({});
    api();
    expect((await submit()).redirectedTo).toBe("/admin/login?ended=1");

    cookies.reset(SIGNED_IN);
    api(undefined, () => Response.json(user("agent", { password_change_required: false })));
    expect((await submit()).redirectedTo).toBe("/admin");
    expect(calledPaths()).not.toContain(CHANGE);
    expect(cookies.get(SESSION_COOKIE)?.value).toBe(MARKER);
    expect(cookies.deletes).toEqual([]);
  });

  it("lets nothing that was typed out: not in an answer, an address, a cookie or a log", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation(() => undefined),
    );
    const answers = [
      undefined,
      refused(401, { code: "invalid_credentials" }),
      refused(401, { code: "invalid_token" }),
      // An API that repeats what it was sent, as a validation error may.
      refused(422, { code: "validation_error", message: CHOSEN, input: CURRENT }),
      refused(429, { code: "rate_limited" }, { "Retry-After": "60" }),
      refused(500, { code: CHOSEN, message: CURRENT }),
      silent(new TypeError(`fetch failed ${CURRENT}`)),
    ];
    for (const answer of answers) {
      cookies.reset(SIGNED_IN);
      api(answer);
      const { state, redirectedTo } = await submit();
      const out = JSON.stringify([
        state,
        redirectedTo,
        cookies.sets,
        cookies.deletes,
        fetchMock.mock.calls.map(([input]) => String(input)),
      ]);
      for (const typed of TYPED) {
        expect(out).not.toContain(JSON.stringify(typed).slice(1, -1));
        expect(out).not.toContain(encodeURIComponent(typed));
      }
    }
    // Nothing at all: a form in a log prints what it holds, and no search of the call shows it.
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });
});
