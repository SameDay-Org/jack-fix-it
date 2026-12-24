import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { auth, FakeCookieJar, RedirectSignal, routeFetch, TOKENS, user } from "@/lib/test-helpers";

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
  };
});

import { ACCESS_COOKIE, REFRESH_COOKIE, SESSION_COOKIE } from "@/lib/session";

import { login } from "./actions";

const EMAIL = "staff.probe@example.com";
const PASSWORD = "probe-password-4821";
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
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

function form(email = EMAIL, password = PASSWORD): FormData {
  const data = new FormData();
  data.set("email", email);
  data.set("password", password);
  return data;
}

async function submit(data: FormData = form()) {
  try {
    return { state: await login({ error: null, email: "" }, data), redirectedTo: null };
  } catch (signal) {
    if (signal instanceof RedirectSignal) return { state: null, redirectedTo: signal.url };
    throw signal;
  }
}

function calledPaths(): string[] {
  return fetchMock.mock.calls.map(([input]) => new URL(String(input)).pathname);
}

describe("login action", () => {
  it("carries the web key and the edge's last address, never the browser's own (#530)", async () => {
    const key = "web-service-key-for-tests-0123456789abcdef";
    vi.stubEnv("WEB_SERVICE_KEY", key);
    vi.stubEnv("CLIENT_IP_HEADER", "x-forwarded-for");
    incoming.current = new Headers({
      "x-forwarded-for": "6.6.6.6, 2001:db8::7",
      "x-jfi-client-ip": "9.9.9.9",
      "x-jfi-web-key": "a-key-the-browser-made-up",
    });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/login": () => Response.json(auth("customer")),
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );

    await submit();

    // The login, and the revoke of a non-staff account's token, both count this visitor.
    expect(calledPaths()).toEqual(["/v1/auth/login", "/v1/auth/logout"]);
    for (const [input, init] of fetchMock.mock.calls) {
      const sent = new Headers(init?.headers);
      expect(sent.get("x-jfi-web-key"), String(input)).toBe(key);
      expect(sent.get("x-jfi-client-ip"), String(input)).toBe("2001:db8::7");
    }
  });

  it.each(["agent", "admin"] as const)("staff_login_sets_cookies (%s)", async (role) => {
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/login": () => Response.json(auth(role)) }));

    const result = await submit(form(`  ${EMAIL}  `));

    expect(result.redirectedTo).toBe("/admin");
    // A new login: its session id prefixes both tokens and leads the marker.
    const sid = cookies.get(SESSION_COOKIE)?.value.split(".")[0];
    expect(sid).toMatch(/^[0-9a-f-]{36}$/);
    expect(cookies.get(SESSION_COOKIE)?.value).toBe(`${sid}.${auth(role).user.id}`);
    expect(cookies.get(ACCESS_COOKIE)?.value).toBe(`${sid}.${TOKENS.access_token}`);
    expect(cookies.get(REFRESH_COOKIE)?.value).toBe(`${sid}.${TOKENS.refresh_token}`);
    const [, init] = fetchMock.mock.calls[0]!;
    expect(JSON.parse(String(init?.body))).toEqual({ email: EMAIL, password: PASSWORD });
  });

  it.each(["agent", "admin"] as const)(
    "a temporary password goes straight to the change of it, whatever was asked for (#857) (%s)",
    async (role) => {
      const flagged = { ...auth(role), user: user(role, { password_change_required: true }) };
      fetchMock.mockImplementation(routeFetch({ "/v1/auth/login": () => Response.json(flagged) }));

      for (const next of [null, "/admin/queue?tab=urgent"]) {
        const data = form();
        if (next !== null) data.set("next", next);
        expect((await submit(data)).redirectedTo, String(next)).toBe("/admin/change-password");
      }
      // Signed in: that page and its action go by this session.
      expect(cookies.get(ACCESS_COOKIE)?.value).toMatch(new RegExp(`\\.${TOKENS.access_token}$`));
    },
  );

  it("a password of one's own goes where it was asked to, else to the panel's home", async () => {
    for (const said of [{}, { password_change_required: false }]) {
      const answer = { ...auth("agent"), user: user("agent", said) };
      fetchMock.mockImplementation(routeFetch({ "/v1/auth/login": () => Response.json(answer) }));

      expect((await submit()).redirectedTo).toBe("/admin");
      const data = form();
      data.set("next", "/admin/queue?tab=urgent");
      expect((await submit(data)).redirectedTo).toBe("/admin/queue?tab=urgent");
    }
  });

  it("an account that is not staff is rejected, whatever its password (#857)", async () => {
    const answer = {
      ...auth("customer"),
      user: user("customer", { password_change_required: true }),
    };
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/login": () => Response.json(answer),
        "/v1/auth/logout": () => new Response(null, { status: 204 }),
      }),
    );

    expect((await submit()).state).toEqual({ error: "not_staff", email: EMAIL });
    expect(cookies.sets).toEqual([]);
  });

  it.each(["customer", "pro"] as const)(
    "customer_or_pro_login_is_revoked_and_rejected (%s)",
    async (role) => {
      fetchMock.mockImplementation(
        routeFetch({
          "/v1/auth/login": () => Response.json(auth(role)),
          "/v1/auth/logout": () => new Response(null, { status: 204 }),
        }),
      );

      const result = await submit();

      expect(result.state).toEqual({ error: "not_staff", email: EMAIL });
      expect(calledPaths()).toEqual(["/v1/auth/login", "/v1/auth/logout"]);
      const [, logoutInit] = fetchMock.mock.calls[1]!;
      expect(JSON.parse(String(logoutInit?.body))).toEqual({
        refresh_token: TOKENS.refresh_token,
      });
      expect(cookies.sets).toEqual([]);
    },
  );

  it.each([
    [401, "invalid_credentials", "invalid_credentials"],
    [403, "account_suspended", "account_suspended"],
    [429, "rate_limited", "rate_limited"],
    [422, "validation_error", "invalid_credentials"],
    [500, "internal_error", "unavailable"],
  ])("maps_error_codes_to_messages (%i %s)", async (status, code, expected) => {
    fetchMock.mockResolvedValue(
      Response.json({ error: { code, message: "server text" } }, { status }),
    );

    const result = await submit();

    expect(result.state).toEqual({ error: expected, email: EMAIL });
    expect(cookies.sets).toEqual([]);
  });

  it("maps a network failure to the generic message", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));

    expect((await submit()).state).toEqual({ error: "unavailable", email: EMAIL });
  });

  it("refuses an empty form without calling the API", async () => {
    expect((await submit(form("", ""))).state).toEqual({ error: "invalid_credentials", email: "" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("no_tokens_or_password_in_logs", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation(() => undefined),
    );
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/login": () => Response.json(auth("customer")),
        "/v1/auth/logout": () => Promise.reject(new TypeError("fetch failed")),
      }),
    );

    await submit();
    fetchMock.mockReset();
    fetchMock.mockImplementation(
      routeFetch({ "/v1/auth/login": () => Response.json(auth("admin")) }),
    );
    await submit();

    const logged = spies
      .flatMap((spy) => spy.mock.calls.flat())
      .map(String)
      .join("\n");
    for (const secret of [PASSWORD, EMAIL, TOKENS.access_token, TOKENS.refresh_token]) {
      expect(logged).not.toContain(secret);
    }
  });
});
