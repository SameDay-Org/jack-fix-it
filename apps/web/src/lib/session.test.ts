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
} from "./test-helpers";

const { jar, incoming } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  incoming: { current: new Headers() },
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => incoming.current,
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("./test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
  };
});

import { PATH_HEADER } from "./return-path";
import { READER_COOKIE } from "./reader";
import {
  ACCESS_COOKIE,
  BUSY_PATH,
  busyPath,
  CHANGE_PATH,
  END_PATH,
  ENDED_PARAM,
  endSession,
  LOGIN_PATH,
  mustChangePassword,
  PANEL_PATH,
  passwordChangeAuth,
  REFRESH_COOKIE,
  REFRESH_PATH,
  REFRESHED_COOKIE,
  refreshStaffSession,
  requirePasswordChange,
  SESSION_COOKIE,
  requireStaff,
  setSession,
  staffActionAuth,
  staffAuth,
} from "./session";

const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;
const REFRESH_TTL = "604800"; // not the API default, so the test proves it comes from env

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  incoming.current = new Headers();
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubEnv("REFRESH_TOKEN_TTL_SECONDS", REFRESH_TTL);
  vi.stubEnv("APP_ENV", "development");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

async function redirectOf(run: () => Promise<unknown>): Promise<string> {
  try {
    await run();
  } catch (signal) {
    if (signal instanceof RedirectSignal) return signal.url;
    throw signal;
  }
  throw new Error("expected a redirect");
}

function calledPaths(): string[] {
  return fetchMock.mock.calls.map(([input]) => new URL(String(input)).pathname);
}

describe("session cookies", () => {
  it.each([
    ["development", false],
    ["test", false],
    ["staging", true],
    ["production", true],
  ])("cookies_are_httpOnly_strict_and_secure_when_deployed (%s)", async (env, secure) => {
    vi.stubEnv("APP_ENV", env);

    await setSession(auth("agent"), SID);

    const byName = Object.fromEntries(cookies.sets.map((call) => [call.name, call]));
    for (const name of [ACCESS_COOKIE, REFRESH_COOKIE]) {
      expect(byName[name]!.options).toMatchObject({
        httpOnly: true,
        sameSite: "strict",
        path: "/admin",
        secure,
      });
    }
    expect(byName[ACCESS_COOKIE]!.options.maxAge).toBe(TOKENS.expires_in);
    expect(byName[REFRESH_COOKIE]!.options.maxAge).toBe(Number(REFRESH_TTL));
  });

  it("refuses to set a refresh cookie without the TTL setting", async () => {
    vi.stubEnv("REFRESH_TOKEN_TTL_SECONDS", "");

    await expect(setSession(auth("agent"), SID)).rejects.toThrow("REFRESH_TOKEN_TTL_SECONDS");
  });
});

describe("requireStaff", () => {
  it("returns the staff member checked against /me with the access token", async () => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-1"),
      [REFRESH_COOKIE]: bound("rt-1"),
    });
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => Response.json(user("admin")) }));

    const staff = await requireStaff();

    expect(staff.role).toBe("admin");
    const [, init] = fetchMock.mock.calls[0]!;
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer at-1");
  });

  it("requireStaff_refreshes_once_then_redirects", async () => {
    // 1. The access token is refused: off to the one-time refresh.
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-old"),
      [REFRESH_COOKIE]: bound("rt-old"),
    });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => Response.json({ error: { code: "invalid_token" } }, { status: 401 }),
        "/v1/auth/refresh": () => Response.json(auth("agent")),
      }),
    );
    expect(await redirectOf(requireStaff)).toBe(REFRESH_PATH);

    // 2. The refresh route rotates both cookies and returns to the panel.
    expect(await refreshStaffSession()).toBe(PANEL_PATH);
    expect(cookies.get(ACCESS_COOKIE)?.value).toBe(bound(TOKENS.access_token));

    // 3. The API still refuses the new token: no second refresh, the session ends.
    expect(await redirectOf(requireStaff)).toBe(END_PATH);
    expect(calledPaths().filter((path) => path === "/v1/auth/refresh")).toHaveLength(1);
  });

  it("goes to the session end without a refresh token", async () => {
    cookies.reset({});

    expect(await redirectOf(requireStaff)).toBe(END_PATH);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each(["customer", "pro"] as const)(
    "requireStaff_redirects_non_staff_role (%s)",
    async (role) => {
      cookies.reset({
        [SESSION_COOKIE]: MARKER,
        [ACCESS_COOKIE]: bound("at-1"),
        [REFRESH_COOKIE]: bound("rt-1"),
      });
      fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => Response.json(user(role)) }));

      expect(await redirectOf(requireStaff)).toBe(END_PATH);
    },
  );
});

describe("staffAuth", () => {
  it("gives the login's access token as a bearer header once /me accepted it", async () => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-1"),
      [REFRESH_COOKIE]: bound("rt-1"),
    });
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => Response.json(user("agent")) }));

    const init = await staffAuth();

    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer at-1");
    expect(init.cache).toBe("no-store");
    expect(calledPaths()).toEqual(["/v1/auth/me"]);
  });

  it.each(["customer", "pro"] as const)("gives no header to a %s account", async (role) => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [ACCESS_COOKIE]: bound("at-1") });
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => Response.json(user(role)) }));

    expect(await redirectOf(staffAuth)).toBe(END_PATH);
  });

  it("gives no header without a session", async () => {
    cookies.reset({});

    expect(await redirectOf(staffAuth)).toBe(END_PATH);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("staffActionAuth", () => {
  const unauthorized = () => Response.json({ error: { code: "invalid_token" } }, { status: 401 });

  function bearerOf(init: RequestInit): string | null {
    return new Headers(init.headers).get("Authorization");
  }

  /** Each `/me` answers for the token it was asked with. */
  function meByToken(answers: Record<string, () => Response>) {
    return () => {
      const [, init] = fetchMock.mock.calls.at(-1)!;
      const token = new Headers(init?.headers).get("Authorization")?.replace("Bearer ", "") ?? "";
      return (answers[token] ?? unauthorized)();
    };
  }

  it("gives the bearer of a token /me accepts, and writes no cookie", async () => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-1"),
      [REFRESH_COOKIE]: bound("rt-1"),
    });
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => Response.json(user("agent")) }));

    expect(bearerOf(await staffActionAuth())).toBe("Bearer at-1");
    expect(calledPaths()).toEqual(["/v1/auth/me"]);
    expect(cookies.sets).toEqual([]);
  });

  it.each([
    ["expired (the cookie is gone)", {}, ["/v1/auth/refresh", "/v1/auth/me"]],
    [
      "refused by the API",
      { [ACCESS_COOKIE]: bound("at-old") },
      ["/v1/auth/me", "/v1/auth/refresh", "/v1/auth/me"],
    ],
  ])("renews in place an access token that is %s", async (_, access, paths) => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old"), ...access });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": meByToken({ [TOKENS.access_token]: () => Response.json(user("agent")) }),
        "/v1/auth/refresh": () => Response.json(auth("agent")),
      }),
    );

    const init = await staffActionAuth();

    // One refresh, then the renewed token checked like any other: never a session route.
    expect(bearerOf(init)).toBe(`Bearer ${TOKENS.access_token}`);
    expect(calledPaths()).toEqual(paths);
    const [, refresh] = fetchMock.mock.calls.find(
      ([input]) => new URL(String(input)).pathname === "/v1/auth/refresh",
    )!;
    expect(JSON.parse(String(refresh?.body))).toEqual({ refresh_token: "rt-old" });
    // Both cookies rotate under the login's sid, and the refresh is marked as done.
    expect(cookies.get(ACCESS_COOKIE)?.value).toBe(bound(TOKENS.access_token));
    expect(cookies.get(REFRESH_COOKIE)?.value).toBe(bound(TOKENS.refresh_token));
    expect(cookies.get(REFRESHED_COOKIE)?.value).toBe("1");
    expect(cookies.get(SESSION_COOKIE)?.value).toBe(MARKER);
  });

  it("ends the session when the renewed token is refused too: one refresh, never a loop", async () => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": unauthorized,
        "/v1/auth/refresh": () => Response.json(auth("agent")),
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );

    expect(await redirectOf(staffActionAuth)).toBe(LOGIN_PATH);
    expect(calledPaths().filter((path) => path === "/v1/auth/refresh")).toHaveLength(1);
    expect(calledPaths().at(-1)).toBe("/v1/auth/logout");
    expect([...cookies.values.keys()]).toEqual([]);
  });

  it("does not refresh twice: a refused token after a refresh ends the session", async () => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-new"),
      [REFRESH_COOKIE]: bound("rt-new"),
      [REFRESHED_COOKIE]: "1",
    });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": unauthorized,
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );

    expect(await redirectOf(staffActionAuth)).toBe(LOGIN_PATH);
    expect(calledPaths()).toEqual(["/v1/auth/me", "/v1/auth/logout"]);
    expect([...cookies.values.keys()]).toEqual([]);
  });

  it("goes to the login with the session cleared when the refresh is refused", async () => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/refresh": unauthorized }));

    expect(await redirectOf(staffActionAuth)).toBe(LOGIN_PATH);
    expect(calledPaths()).toEqual(["/v1/auth/refresh"]);
    expect([...cookies.values.keys()]).toEqual([]);
  });

  it.each(["customer", "pro"] as const)("ends the session of a %s account", async (role) => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-1"),
      [REFRESH_COOKIE]: bound("rt-1"),
    });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => Response.json(user(role)),
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );

    expect(await redirectOf(staffActionAuth)).toBe(LOGIN_PATH);
    // Never a refresh for an account that is not staff; its refresh token is revoked.
    expect(calledPaths()).toEqual(["/v1/auth/me", "/v1/auth/logout"]);
    expect([...cookies.values.keys()]).toEqual([]);
  });

  it("goes to the login without a session, asking nothing of the API", async () => {
    cookies.reset({});

    expect(await redirectOf(staffActionAuth)).toBe(LOGIN_PATH);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("an account with a temporary password (#857)", () => {
  const SIGNED_IN = {
    [SESSION_COOKIE]: MARKER,
    [ACCESS_COOKIE]: bound("at-1"),
    [REFRESH_COOKIE]: bound("rt-1"),
  };
  const unauthorized = () => Response.json({ error: { code: "invalid_token" } }, { status: 401 });
  const temporary = (role: "agent" | "admin" | "customer" = "agent") =>
    Response.json(user(role, { password_change_required: true }));
  /** The change's credentials, asked for by a page drawn for the account signed in. */
  const changeAuth = () => passwordChangeAuth(user("agent").id);
  /** The account's own password: said so, or not said at all (an API older than #856). */
  const own = [
    ["false", { password_change_required: false }],
    ["absent", {}],
  ] as const;

  beforeEach(() => {
    cookies.reset(SIGNED_IN);
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => temporary() }));
  });

  it("is the one /me says must change it: anything but true is a password of their own", () => {
    expect(mustChangePassword({ password_change_required: true })).toBe(true);
    expect(mustChangePassword({ password_change_required: false })).toBe(false);
    expect(mustChangePassword({})).toBe(false);
  });

  it.each([
    ["a page", requireStaff],
    ["a route handler", staffAuth],
    ["a server action", staffActionAuth],
  ])("%s sends it to the change page, still signed in, and gives it nothing", async (_, check) => {
    expect(await redirectOf(check)).toBe(CHANGE_PATH);

    expect(calledPaths()).toEqual(["/v1/auth/me"]);
    expect(cookies.sets).toEqual([]);
    expect(cookies.deletes).toEqual([]);
  });

  it("an admin's too", async () => {
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => temporary("admin") }));

    expect(await redirectOf(requireStaff)).toBe(CHANGE_PATH);
  });

  it("the change page takes it, and gives back who it is", async () => {
    expect(await requirePasswordChange()).toMatchObject({ id: user("agent").id, role: "agent" });
  });

  it.each(own)("any other account goes from the change to the panel (%s)", async (_, said) => {
    fetchMock.mockImplementation(
      routeFetch({ "/v1/auth/me": () => Response.json(user("agent", said)) }),
    );

    expect(await redirectOf(requirePasswordChange)).toBe(PANEL_PATH);
    expect(await redirectOf(changeAuth)).toBe(PANEL_PATH);
    // And the panel takes it, as ever.
    expect((await requireStaff()).role).toBe("agent");
    expect(new Headers((await staffActionAuth()).headers).get("Authorization")).toBe("Bearer at-1");
  });

  it("the change page has the panel's own checks: the session's end, and the one refresh", async () => {
    incoming.current = new Headers({ [PATH_HEADER]: CHANGE_PATH });
    // A refused token: the refresh. It names no page to come back to: the panel sends it here.
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": unauthorized }));
    expect(await redirectOf(requirePasswordChange)).toBe(REFRESH_PATH);

    // Not staff, whatever its password; then no session at all.
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => temporary("customer") }));
    expect(await redirectOf(requirePasswordChange)).toBe(END_PATH);
    expect(await redirectOf(requireStaff)).toBe(END_PATH);
    cookies.reset({});
    expect(await redirectOf(requirePasswordChange)).toBe(END_PATH);
  });

  it("the change itself gets its bearer and the visitor's address, and is never stored", async () => {
    vi.stubEnv("WEB_SERVICE_KEY", "web-service-key-for-tests-0123456789abcdef");
    vi.stubEnv("CLIENT_IP_HEADER", "x-forwarded-for");
    incoming.current = new Headers({
      "x-forwarded-for": "6.6.6.6, 203.0.113.9",
      "x-jfi-client-ip": "9.9.9.9",
      "x-jfi-web-key": "a-key-the-browser-made-up",
      authorization: "Bearer a-token-the-browser-made-up",
    });

    const init = await changeAuth();

    expect(Object.fromEntries(new Headers(init.headers))).toEqual({
      authorization: "Bearer at-1",
      "x-jfi-client-ip": "203.0.113.9",
      "x-jfi-web-key": "web-service-key-for-tests-0123456789abcdef",
    });
    expect(init.cache).toBe("no-store");
    expect(cookies.sets).toEqual([]);
  });

  it("the change renews an expired access token in place, as the panel's actions do", async () => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => temporary(),
        "/v1/auth/refresh": () => Response.json(auth("agent")),
      }),
    );

    const init = await changeAuth();

    expect(new Headers(init.headers).get("Authorization")).toBe(`Bearer ${TOKENS.access_token}`);
    expect(calledPaths()).toEqual(["/v1/auth/refresh", "/v1/auth/me"]);
    expect(cookies.get(SESSION_COOKIE)?.value).toBe(MARKER);
  });

  it("the change is for the account its page was drawn for, and no other", async () => {
    const another = "9b0e6c1e-0000-4000-8000-00000000000a";
    expect(await redirectOf(() => passwordChangeAuth(another))).toBe(CHANGE_PATH);
    expect(calledPaths()).toEqual(["/v1/auth/me"]);
    expect(cookies.sets).toEqual([]);
    expect(cookies.deletes).toEqual([]);
  });

  it("the change ends a session that is over at a sign-in that says why, the panel at the plain one", async () => {
    fetchMock.mockImplementation(
      routeFetch({ "/v1/auth/me": unauthorized, "/v1/auth/refresh": unauthorized }),
    );
    expect(await redirectOf(changeAuth)).toBe(`${LOGIN_PATH}?${ENDED_PARAM}=1`);
    expect([...cookies.values.keys()]).toEqual([]);

    cookies.reset(SIGNED_IN);
    expect(await redirectOf(staffActionAuth)).toBe(LOGIN_PATH);
  });

  it("a busy API at the refresh is the change's own to say: no busy page, still signed in", async () => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/refresh": () =>
          Response.json({ error: { code: "x" } }, { status: 429, headers: { "Retry-After": "2" } }),
      }),
    );
    await expect(changeAuth()).rejects.toThrow("too busy to renew the session");
    // The panel's actions still leave for the busy page (#530).
    expect(await redirectOf(staffActionAuth)).toBe(`${BUSY_PATH}?wait=2`);
    expect([...cookies.values.keys()].sort()).toEqual([REFRESH_COOKIE, SESSION_COOKIE].sort());
  });
});

describe("refreshStaffSession", () => {
  it("refresh_rotates_both_cookies", async () => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-old"),
      [REFRESH_COOKIE]: bound("rt-old"),
    });
    fetchMock.mockImplementation(
      routeFetch({ "/v1/auth/refresh": () => Response.json(auth("agent")) }),
    );

    expect(await refreshStaffSession()).toBe(PANEL_PATH);

    const [, init] = fetchMock.mock.calls[0]!;
    expect(JSON.parse(String(init?.body))).toEqual({ refresh_token: "rt-old" });
    expect(cookies.get(ACCESS_COOKIE)?.value).toBe(bound(TOKENS.access_token));
    expect(cookies.get(REFRESH_COOKIE)?.value).toBe(bound(TOKENS.refresh_token));
    expect(cookies.get(REFRESHED_COOKIE)?.value).toBe("1");
  });

  it("clears the session and goes to the login when the refresh is refused", async () => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-old"),
      [REFRESH_COOKIE]: bound("rt-old"),
    });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/refresh": () =>
          Response.json({ error: { code: "invalid_refresh_token" } }, { status: 401 }),
      }),
    );

    expect(await refreshStaffSession()).toBe(LOGIN_PATH);
    expect(cookies.values.size).toBe(0);
  });

  it("revokes and clears when the refreshed account is no longer staff", async () => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/refresh": () => Response.json(auth("customer")),
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );

    expect(await refreshStaffSession()).toBe(LOGIN_PATH);
    expect(calledPaths()).toEqual(["/v1/auth/refresh", "/v1/auth/logout"]);
    expect(cookies.values.size).toBe(0);
    expect(cookies.sets.filter((call) => call.name === ACCESS_COOKIE)).toEqual([]);
  });
});

describe("endSession", () => {
  it.each([
    ["the API is down", () => Promise.reject(new TypeError("fetch failed"))],
    ["the API errors", () => Promise.resolve(new Response(null, { status: 500 }))],
    ["the API answers", () => Promise.resolve(new Response(null, { status: 204 }))],
  ])("logout_clears_cookies_even_if_api_fails (%s)", async (_, answer) => {
    cookies.reset({
      [SESSION_COOKIE]: MARKER,
      [ACCESS_COOKIE]: bound("at-1"),
      [REFRESH_COOKIE]: bound("rt-1"),
      [REFRESHED_COOKIE]: "1",
      [READER_COOKIE]: "a-random-value",
    });
    fetchMock.mockImplementation(answer);

    await endSession();

    expect(cookies.values.size).toBe(0);
    // Each at the path it was set at: a browser keeps one that is taken away at another.
    for (const { name, path } of cookies.deletes) {
      expect(path, name).toBe(name === READER_COOKIE ? "/" : "/admin");
    }
    const [, init] = fetchMock.mock.calls[0]!;
    expect(JSON.parse(String(init?.body))).toEqual({ refresh_token: "rt-1" });
  });
});

describe("the visitor's address on the auth calls (#530)", () => {
  const KEY = "web-service-key-for-tests-0123456789abcdef";

  /** The headers the API got on `path`'s call. */
  function sentTo(path: string): Headers {
    const call = fetchMock.mock.calls.find(([input]) => new URL(String(input)).pathname === path);
    return new Headers(call?.[1]?.headers);
  }

  async function refreshAndEnd(): Promise<void> {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/refresh": () => Response.json(auth("agent")),
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );
    expect(await refreshStaffSession()).toBe(PANEL_PATH);
    await endSession();
  }

  beforeEach(() => {
    vi.stubEnv("WEB_SERVICE_KEY", KEY);
    vi.stubEnv("CLIENT_IP_HEADER", "x-forwarded-for");
    // What a browser may send: a spoofed first hop, and our own headers, forged.
    incoming.current = new Headers({
      "x-forwarded-for": "6.6.6.6, 203.0.113.9",
      "x-jfi-client-ip": "9.9.9.9",
      "x-jfi-web-key": "a-key-the-browser-made-up",
    });
  });

  it("the refresh and the sign-out carry the web key and the edge's last address", async () => {
    await refreshAndEnd();

    for (const path of ["/v1/auth/refresh", "/v1/auth/logout"]) {
      expect(sentTo(path).get("x-jfi-web-key"), path).toBe(KEY);
      expect(sentTo(path).get("x-jfi-client-ip"), path).toBe("203.0.113.9");
    }
  });

  it.each([
    ["no CLIENT_IP_HEADER", "", "6.6.6.6, 203.0.113.9"],
    ["no valid address in it", "x-forwarded-for", "6.6.6.6, unknown"],
    ["CLIENT_IP_HEADER naming our own header", "x-jfi-client-ip", "6.6.6.6, 203.0.113.9"],
  ])("with %s, no address is sent; the key still is", async (_, header, forwarded) => {
    vi.stubEnv("CLIENT_IP_HEADER", header);
    incoming.current.set("x-forwarded-for", forwarded);

    await refreshAndEnd();

    for (const path of ["/v1/auth/refresh", "/v1/auth/logout"]) {
      expect(sentTo(path).get("x-jfi-client-ip"), path).toBeNull();
      expect(sentTo(path).get("x-jfi-web-key"), path).toBe(KEY);
    }
  });

  it("never passes on a key the browser sent", async () => {
    vi.stubEnv("WEB_SERVICE_KEY", "");

    await refreshAndEnd();

    for (const path of ["/v1/auth/refresh", "/v1/auth/logout"]) {
      expect(sentTo(path).get("x-jfi-web-key"), path).toBeNull();
    }
  });
});

describe("a busy API on the refresh (#530)", () => {
  const SESSION = {
    [SESSION_COOKIE]: MARKER,
    [ACCESS_COOKIE]: bound("at-old"),
    [REFRESH_COOKIE]: bound("rt-old"),
  };
  const timeout = () =>
    Promise.reject(new DOMException("The operation timed out.", "TimeoutError"));

  it.each([
    [
      "a 429 with its wait",
      () =>
        Promise.resolve(
          Response.json(
            { error: { code: "rate_limited", message: "m" } },
            { status: 429, headers: { "Retry-After": "3" } },
          ),
        ),
      3,
    ],
    [
      "a 503",
      () => Promise.resolve(Response.json({ error: { code: "unavailable" } }, { status: 503 })),
      null,
    ],
    ["no answer (down)", () => Promise.reject(new TypeError("fetch failed")), null],
    ["no answer in time", timeout, null],
  ])("keeps the session on %s", async (_, answer, retryAfterSeconds) => {
    cookies.reset(SESSION);
    fetchMock.mockImplementation(answer);

    expect(await refreshStaffSession()).toEqual({ busy: true, retryAfterSeconds });

    // Nothing cleared, nothing rotated, nothing revoked: the staff member is still signed in.
    expect(cookies.deletes).toEqual([]);
    expect(cookies.sets).toEqual([]);
    expect(calledPaths()).toEqual(["/v1/auth/refresh"]);
  });

  it.each([401, 500])("a %s still ends the session", async (status) => {
    cookies.reset(SESSION);
    fetchMock.mockImplementation(async () =>
      Response.json({ error: { code: "x" } }, { status, headers: { "Retry-After": "3" } }),
    );

    expect(await refreshStaffSession()).toBe(LOGIN_PATH);
    expect(cookies.values.size).toBe(0);
  });

  it("a server action waits on the busy page, still signed in", async () => {
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    incoming.current = new Headers({ [PATH_HEADER]: "/admin/queue?tab=urgent" });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/refresh": () =>
          Response.json(
            { error: { code: "rate_limited" } },
            { status: 429, headers: { "Retry-After": "2" } },
          ),
      }),
    );

    expect(await redirectOf(staffActionAuth)).toBe(
      `${BUSY_PATH}?next=%2Fadmin%2Fqueue%3Ftab%3Durgent&wait=2`,
    );
    expect(calledPaths()).toEqual(["/v1/auth/refresh"]);
    expect([...cookies.values.keys()].sort()).toEqual([REFRESH_COOKIE, SESSION_COOKIE].sort());
  });

  it("the busy page gets the wait only when it is 1 to 5 seconds", () => {
    expect(busyPath("/admin/kpis", 5)).toBe(`${BUSY_PATH}?next=%2Fadmin%2Fkpis&wait=5`);
    expect(busyPath(null, 1)).toBe(`${BUSY_PATH}?wait=1`);
    for (const wait of [6, 60, 0, null]) expect(busyPath(null, wait), String(wait)).toBe(BUSY_PATH);
  });
});
