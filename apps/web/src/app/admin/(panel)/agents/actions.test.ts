import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, RedirectSignal, routeFetch } from "@/lib/test-helpers";

const { jar, revalidatePath } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  revalidatePath: vi.fn(),
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/cache", () => ({ revalidatePath }));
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

import { ACCESS_TOKEN, me, signIn } from "../support/support-test-helpers";
import { createAgent, deactivateAgent, reactivateAgent, setTemporaryPassword } from "./actions";
import type { AgentError, Answer, TeamMember } from "./agents";

const AGENT_ID = "3c1e0f3a-2222-4333-8444-655566667777";
const LIST = "/v1/admin/agents";
const CREATE = `${LIST}/temporary`;
const PASSWORD = `${LIST}/${AGENT_ID}/temporary-password`;
const DEACTIVATE = `${LIST}/${AGENT_ID}/deactivate`;
const REACTIVATE = `${LIST}/${AGENT_ID}/reactivate`;
/** What was typed: spaces and signs included, since a password is sent exactly as it is. */
const TYPED = " typed+probe&4821 ñ ";

const MEMBER: TeamMember = {
  id: AGENT_ID,
  first_name: "Ana",
  last_name: "Pérez",
  email: "ana.probe@example.com",
  role: "agent",
  status: "active",
  created_at: "2026-12-01T10:00:00Z",
  invite: null,
  password_state: "own",
  permissions: [],
};

type Reply = () => Response | Promise<Response>;
const member =
  (extra: Partial<TeamMember> = {}, status = 200): Reply =>
  () =>
    Response.json({ ...MEMBER, ...extra }, { status });
const refusal =
  (status: number, error: Record<string, unknown> = {}): Reply =>
  () =>
    Response.json({ error: { message: "the API's own words", ...error } }, { status });
const nothing: Reply = () => new Response(null, { status: 204 });
const silence: Reply = () => Promise.reject(new TypeError("fetch failed"));

const fetchMock = vi.fn<typeof fetch>();
const printed = () =>
  [console.log, console.info, console.warn, console.error, console.debug].flatMap(
    (method) => vi.mocked(method).mock.calls,
  );

beforeEach(() => {
  const cookies = new FakeCookieJar();
  signIn(cookies);
  jar.current = cookies;
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
  for (const method of ["log", "info", "warn", "error", "debug"] as const) {
    vi.spyOn(console, method).mockImplementation(() => {});
  }
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  fetchMock.mockReset();
  revalidatePath.mockReset();
});

/** The API: who is signed in, and what it answers to the one call an action makes. */
function api(path: string, reply: Reply, who: Reply = () => me("admin")): void {
  fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": who, [path]: reply }));
}

function form(fields: Record<string, string>): FormData {
  const data = new FormData();
  for (const [name, value] of Object.entries(fields)) data.set(name, value);
  return data;
}
const NEW = {
  first_name: " Ana ",
  last_name: "Pérez",
  email: " Ana.Probe@example.com ",
  locale: "es",
  temporary_password: TYPED,
};
const password = (value = TYPED) => form({ temporary_password: value });

const calls = () =>
  fetchMock.mock.calls.map(([input, init]) => {
    const url = new URL(String(input));
    return { path: url.pathname, search: url.search, method: init?.method, init };
  });
/** The one call besides asking who is signed in. */
function change() {
  const found = calls().filter(({ path }) => path !== "/v1/auth/me");
  expect(found).toHaveLength(1);
  return found[0]!;
}

/** Each action with a good call of it, its address in the API and an answer that accepts it. */
const ACTIONS: readonly [string, string, () => Promise<Answer<unknown>>, Reply][] = [
  ["create", CREATE, () => createAgent(form(NEW)), member({}, 201)],
  ["set a password", PASSWORD, () => setTemporaryPassword(AGENT_ID, password()), nothing],
  ["deactivate", DEACTIVATE, () => deactivateAgent(AGENT_ID, form({ reason: "" })), member()],
  ["reactivate", REACTIVATE, () => reactivateAgent(AGENT_ID, form({ reason: "" })), member()],
];

describe("creating an agent (#857)", () => {
  it("sends what the form holds, the password exactly as typed, and answers the login", async () => {
    // What the agent will type is what the API stored, whatever the form held.
    api(CREATE, member({ email: "stored.probe@example.com" }, 201));

    expect(await createAgent(form(NEW))).toEqual({
      done: { login: "stored.probe@example.com" },
      problem: null,
    });

    const { method, search, init } = change();
    expect({ method, search }).toEqual({ method: "POST", search: "" });
    expect(JSON.parse(String(init?.body))).toEqual({
      first_name: "Ana",
      last_name: "Pérez",
      email: "ana.probe@example.com",
      locale: "es",
      temporary_password: TYPED,
    });
    expect(new Headers(init?.headers).get("authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    // The answer would bring the page with it, and the password is still on the one in the browser.
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("asks the API nothing for a form that is not one", async () => {
    api(CREATE, member({}, 201));
    expect(await createAgent(new FormData())).toEqual({
      done: null,
      problem: { error: "not_accepted", amount: null },
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(revalidatePath).not.toHaveBeenCalled();
  });
});

describe("a new temporary password", () => {
  it("is put on the agent's account, exactly as typed", async () => {
    api(PASSWORD, nothing);

    expect(await setTemporaryPassword(AGENT_ID, password())).toEqual({ done: true, problem: null });

    const { method, search, init } = change();
    expect({ method, search }).toEqual({ method: "PUT", search: "" });
    expect(JSON.parse(String(init?.body))).toEqual({ temporary_password: TYPED });
    expect(new Headers(init?.headers).get("authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    // The answer would bring the page with it, and the password is still on the one in the browser.
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("is asked for before anything is sent", async () => {
    api(PASSWORD, nothing);
    expect(await setTemporaryPassword(AGENT_ID, password(""))).toEqual({
      done: null,
      problem: { error: "temporary_password", amount: null },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("turning an account off and on", () => {
  it.each([
    ["deactivate", DEACTIVATE, deactivateAgent],
    ["reactivate", REACTIVATE, reactivateAgent],
  ] as const)("%s: a reason is sent as typed, less the spaces around it", async (_, path, act) => {
    api(path, member());
    // A form sends a line break as two characters; the API's limit counts one.
    expect(await act(AGENT_ID, form({ reason: "  Left the team.\r\nAsked by Sam.  " }))).toEqual({
      done: true,
      problem: null,
    });
    const { method, init } = change();
    expect(method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ reason: "Left the team.\nAsked by Sam." });
    expect(revalidatePath.mock.calls).toEqual([["/admin/agents"]]);
  });

  it.each([
    ["deactivate", DEACTIVATE, deactivateAgent],
    ["reactivate", REACTIVATE, reactivateAgent],
  ] as const)(
    "%s: no reason is no body, since the API takes no empty one",
    async (_, path, act) => {
      for (const none of [form({ reason: " \r\n " }), form({})]) {
        fetchMock.mockClear();
        api(path, member());
        await act(AGENT_ID, none);
        expect(change().init?.body).toBeUndefined();
      }
    },
  );

  it("never cuts a reason short: the API says no to one that is too long", async () => {
    api(DEACTIVATE, refusal(422, { code: "validation_error" }));
    const long = "a".repeat(501);
    expect(await deactivateAgent(AGENT_ID, form({ reason: long }))).toEqual({
      done: null,
      problem: { error: "not_accepted", amount: null },
    });
    expect(JSON.parse(String(change().init?.body))).toEqual({ reason: long });
  });
});

describe("what every action does when it is not done", () => {
  it.each<[string, Reply, AgentError, number | null, boolean]>([
    // name, the API's answer, what the page says, the number in it, the list is read again
    ["403", refusal(403, { code: "forbidden" }), "forbidden", null, false],
    ["404", refusal(404, { code: "not_found" }), "not_found", null, true],
    ["409 email", refusal(409, { code: "email_already_registered" }), "email_taken", null, true],
    ["409 off", refusal(409, { code: "agent_already_inactive" }), "already_inactive", null, true],
    ["409 on", refusal(409, { code: "agent_already_active" }), "already_active", null, true],
    ["409 of another kind", refusal(409, { code: "other" }), "unavailable", null, false],
    ["422 short", refusal(422, { code: "validation_error", min_length: 9 }), "too_short", 9, false],
    ["422 long", refusal(422, { code: "validation_error", max_length: 77 }), "too_long", 77, false],
    ["422", refusal(422, { code: "validation_error" }), "not_accepted", null, false],
    ["429", refusal(429, { code: "rate_limited" }), "unavailable", null, false],
    ["500", refusal(500), "unavailable", null, false],
    ["503", refusal(503), "unavailable", null, false],
    // Nobody knows what became of it, and a page that cannot be read would take the form with it.
    ["no answer", silence, "unconfirmed", null, false],
  ])("%s", async (_, reply, error, amount, readAgain) => {
    for (const [, path, act] of ACTIONS) {
      fetchMock.mockReset();
      revalidatePath.mockReset();
      api(path, reply);

      expect(await act()).toEqual({ done: null, problem: { error, amount } });

      // Once: a change that may have gone through is never sent again from here.
      expect(calls().filter((call) => call.path === path)).toHaveLength(1);
      expect(revalidatePath.mock.calls).toEqual(readAgain ? [["/admin/agents"]] : []);
    }
  });

  it.each(ACTIONS)(
    "%s: nothing is sent when the API cannot say who asks",
    async (_, path, act, ok) => {
      api(path, ok, silence);
      expect(await act()).toEqual({ done: null, problem: { error: "unavailable", amount: null } });
      expect(calls().map((call) => call.path)).not.toContain(path);
      expect(revalidatePath).not.toHaveBeenCalled();
    },
  );

  it.each(ACTIONS)(
    "%s: a session that is over goes to the sign-in, nothing sent",
    async (_, path, act, ok) => {
      api(path, ok);
      jar.current = new FakeCookieJar();
      await expect(act()).rejects.toBeInstanceOf(RedirectSignal);
      expect(calls().map((call) => call.path)).not.toContain(path);
    },
  );

  it.each([
    ["set a password", (id: string) => setTemporaryPassword(id, password())],
    ["deactivate", (id: string) => deactivateAgent(id, form({}))],
    ["reactivate", (id: string) => reactivateAgent(id, form({}))],
  ])("%s: an id that is not one never becomes part of an address", async (_, act) => {
    fetchMock.mockImplementation(() => Promise.reject(new Error("nothing may be asked")));
    for (const id of ["", "../auth/me", `${AGENT_ID}/../..`, `${AGENT_ID}?x=1`]) {
      expect(await act(id)).toEqual({ done: null, problem: { error: "not_found", amount: null } });
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("where a temporary password goes", () => {
  it("only in the body of the one call: not in an answer, an address, a header, a cookie or a log", async () => {
    const forms = [TYPED, TYPED.trim(), encodeURIComponent(TYPED), JSON.stringify(TYPED)];
    const outcomes: Reply[] = [
      member({}, 201),
      refusal(409, { code: "email_already_registered" }),
      refusal(422, { code: "validation_error", min_length: 9 }),
      refusal(500),
      silence,
    ];
    for (const outcome of outcomes) {
      for (const [path, act] of [
        [CREATE, () => createAgent(form(NEW))],
        [PASSWORD, () => setTemporaryPassword(AGENT_ID, password())],
      ] as const) {
        fetchMock.mockReset();
        const cookies = new FakeCookieJar();
        signIn(cookies);
        jar.current = cookies;
        api(path, path === PASSWORD && outcome === outcomes[0] ? nothing : outcome);

        const answer = await act();

        const elsewhere = JSON.stringify({
          answer,
          addresses: fetchMock.mock.calls.map(([input]) => String(input)),
          headers: fetchMock.mock.calls.map(([, init]) => [...new Headers(init?.headers)]),
          cookies: [...cookies.values, ...cookies.sets.map(({ value }) => value)],
          read: revalidatePath.mock.calls,
        });
        for (const secret of forms) expect(elsewhere).not.toContain(secret);
        // Nothing at all: a form in a log prints what it holds, and no search of the call shows it.
        expect(printed()).toEqual([]);
        expect(JSON.parse(String(change().init?.body)).temporary_password).toBe(TYPED);
      }
    }
  });
});
