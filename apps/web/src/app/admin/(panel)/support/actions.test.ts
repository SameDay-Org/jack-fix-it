import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { REFRESH_COOKIE, SESSION_COOKIE } from "@/lib/session";
import {
  auth,
  bound,
  FakeCookieJar,
  MARKER,
  RedirectSignal,
  routeFetch,
  TOKENS,
} from "@/lib/test-helpers";

const { jar, revalidatePath } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  revalidatePath: vi.fn<(path: string) => void>(),
}));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("@/lib/test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
  };
});
vi.mock("next/cache", () => ({ revalidatePath }));

import { type ReplyState, resendReply, sendReply, setTicketStatus } from "./actions";
import {
  ACCESS_TOKEN,
  me,
  reply,
  REPLY_ID,
  requestsTo,
  signIn,
  ticket,
  TICKET_ID,
} from "./support-test-helpers";
import { isUuid, REPLY_MAX_LENGTH, type ReplyEmailStatus, type Since } from "./tickets";

const TICKET = `/v1/admin/support/tickets/${TICKET_ID}`;
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubEnv("REFRESH_TOKEN_TTL_SECONDS", "2592000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  revalidatePath.mockReset();
});

function api(patch: () => Response, role: "agent" | "admin" | "customer" = "agent"): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me(role),
      "/v1/auth/logout": () => new Response(null, { status: 204 }),
      [TICKET]: patch,
    }),
  );
}

function form(status: string | null): FormData {
  const data = new FormData();
  if (status !== null) data.set("status", status);
  return data;
}

async function submit(status: string | null, ticketId = TICKET_ID) {
  return setTicketStatus(ticketId, { error: null, saved: false, since: null }, form(status));
}

function paths(): string[] {
  return fetchMock.mock.calls.map(([input]) => new URL(String(input)).pathname);
}

/** What says nothing of whether the change was saved: an error may come after it (#953). */
const DOUBTS: ReadonlyArray<[string, () => Response]> = [
  [
    "no answer",
    () => {
      throw new TypeError("fetch failed");
    },
  ],
  [
    "500",
    () => Response.json({ error: { code: "internal_error", message: "x" } }, { status: 500 }),
  ],
  // Not even the API's own answer.
  ["502", () => new Response("<html>Bad gateway</html>", { status: 502 })],
  ["503", () => Response.json({ error: { code: "forbidden", message: "x" } }, { status: 503 })],
];

describe("setTicketStatus", () => {
  it.each(["open", "in_progress", "closed"])(
    "changes the status through the API with the staff token (%s)",
    async (status) => {
      api(() => Response.json(ticket()));

      const state = await submit(status);

      expect(state).toEqual({ error: null, saved: true, since: { status } });
      // The session is checked first, then the one PATCH.
      expect(paths()).toEqual(["/v1/auth/me", TICKET]);
      const [request] = requestsTo(fetchMock.mock.calls, TICKET);
      expect(request?.init?.method).toBe("PATCH");
      expect(JSON.parse(String(request?.init?.body))).toEqual({ status });
      expect(new Headers(request?.init?.headers).get("Authorization")).toBe(
        `Bearer ${ACCESS_TOKEN}`,
      );
      expect(revalidatePath.mock.calls.map(([path]) => path)).toEqual([
        `/admin/support/${TICKET_ID}`,
        "/admin/support",
      ]);
    },
  );

  it.each([
    ["an unknown status", "archived", TICKET_ID],
    ["no status", null, TICKET_ID],
    ["an id that is not a UUID", "closed", "not-a-uuid"],
    ["an id that walks the path", "closed", ".."],
    ["an id with a path in it", "closed", `${TICKET_ID}/../../auth/logout`],
  ])("refuses %s before anything is asked", async (_, status, ticketId) => {
    api(() => Response.json(ticket()));

    const state = await submit(status, ticketId);

    expect(state).toEqual({ error: "unavailable", saved: false, since: null });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it.each([
    // Who asks, or the ticket: what was read of it is not to be shown. The rest is about the change.
    [404, "not_found", { denied: true }],
    [403, "forbidden", { denied: true }],
    [401, "unavailable", { denied: true }],
    [422, "unavailable", null],
    [429, "unavailable", null],
  ] as const)(
    "reports a refusal (%i), and reads again only what it ends",
    async (status, error, since) => {
      api(() => Response.json({ error: { code: "x", message: "x" } }, { status }));

      expect(await submit("closed")).toEqual({ error, saved: false, since });
      const read = revalidatePath.mock.calls.map(([path]) => path);
      expect(read).toEqual(since ? [`/admin/support/${TICKET_ID}`] : []);
    },
  );

  it.each(DOUBTS)(
    "says it is not known whether it was saved (%s), asked once, and leaves the page as it is",
    async (_, answer) => {
      api(answer);

      expect(await submit("closed")).toEqual({ error: "unconfirmed", saved: false, since: null });
      expect(requestsTo(fetchMock.mock.calls, TICKET)).toHaveLength(1);
      // A page that cannot be read again would take a reply being written along with it.
      expect(revalidatePath).not.toHaveBeenCalled();
    },
  );

  it("renews an expired access token in place and still changes the status", async () => {
    // Fifteen minutes on a ticket: the access cookie is gone, the refresh cookie is not.
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/refresh": () => Response.json(auth("agent")),
        "/v1/auth/me": () => me("agent"),
        [TICKET]: () => Response.json(ticket()),
      }),
    );

    const state = await submit("closed");

    // No redirect to a session route: the click is applied, with the renewed token.
    expect(state).toEqual({ error: null, saved: true, since: { status: "closed" } });
    expect(paths()).toEqual(["/v1/auth/refresh", "/v1/auth/me", TICKET]);
    const [request] = requestsTo(fetchMock.mock.calls, TICKET);
    expect(new Headers(request?.init?.headers).get("Authorization")).toBe(
      `Bearer ${TOKENS.access_token}`,
    );
    expect(cookies.get(REFRESH_COOKIE)?.value).toBe(bound(TOKENS.refresh_token));
  });

  it.each(["customer", "none"] as const)(
    "changes nothing without a staff session (%s)",
    async (who) => {
      if (who === "none") cookies.reset({});
      api(() => Response.json(ticket()), "customer");

      // To the login, never to a session route (Next would follow that one on the server).
      await expect(submit("closed")).rejects.toMatchObject(new RedirectSignal("/admin/login"));

      expect(paths()).not.toContain(TICKET);
      expect(revalidatePath).not.toHaveBeenCalled();
    },
  );
});

const REPLIES = `${TICKET}/replies`;
const RESEND = `${REPLIES}/${REPLY_ID}/resend`;
const NONCE = "11111111-2222-4333-8444-555555555555";
const START: ReplyState = {
  error: null,
  sent: 0,
  email: null,
  replyId: null,
  nonce: NONCE,
  text: "",
  since: null,
};

function replyApi(post: () => Response): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me("agent"), [REPLIES]: post, [RESEND]: post }),
  );
}

/** What sending, or sending again, answers: the reply and its ticket's status. */
const stored = (email_status: ReplyEmailStatus = "sent", status = 201) =>
  Response.json({ ...reply({ email_status }), ticket_status: "in_progress" }, { status });
const refusal = (status: number, code: string) =>
  Response.json({ error: { code, message: "x" } }, { status });

function replyForm(body: string | null, nonce: string | null = NONCE): FormData {
  const data = new FormData();
  if (body !== null) data.set("body", body);
  if (nonce !== null) data.set("nonce", nonce);
  return data;
}

const keyOf = (call: number) =>
  new Headers(requestsTo(fetchMock.mock.calls, REPLIES)[call]?.init?.headers).get(
    "Idempotency-Key",
  );

describe("sendReply (#776)", () => {
  it("stores the reply through the API, trimmed, with the staff token and a key of its own", async () => {
    replyApi(() => stored());

    const state = await sendReply(TICKET_ID, START, replyForm("  We fixed it.\nTry again.  "));

    expect(paths()).toEqual(["/v1/auth/me", REPLIES]);
    const [request] = requestsTo(fetchMock.mock.calls, REPLIES);
    expect(request?.init?.method).toBe("POST");
    expect(JSON.parse(String(request?.init?.body))).toEqual({ body: "We fixed it.\nTry again." });
    const headers = new Headers(request?.init?.headers);
    expect(headers.get("Authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    expect(isUuid(headers.get("Idempotency-Key") ?? "")).toBe(true);
    // One more reply stored, its email's outcome and which reply that is (the form holds its
    // line against the thread, B1 of #862), an empty field and a nonce of the next one.
    expect(state).toEqual({
      error: null,
      sent: 1,
      email: "sent",
      replyId: REPLY_ID,
      nonce: state.nonce,
      text: "",
      since: { status: "in_progress", emails: { [REPLY_ID]: "sent" } },
    });
    expect(isUuid(state.nonce)).toBe(true);
    expect(state.nonce).not.toBe(NONCE);
    // The thread and the ticket's status are read again, and the list marks it as answered.
    expect(revalidatePath.mock.calls.map(([path]) => path)).toEqual([
      `/admin/support/${TICKET_ID}`,
      "/admin/support",
    ]);
  });

  it("says when the reply was stored and its email was not delivered", async () => {
    replyApi(() => stored("failed"));

    const state = await sendReply(TICKET_ID, { ...START, sent: 2 }, replyForm("Hello"));

    expect(state).toMatchObject({
      error: null,
      sent: 3,
      email: "failed",
      replyId: REPLY_ID,
      text: "",
    });
    expect(revalidatePath).toHaveBeenCalledTimes(2);
  });

  it("sends the same text again as the same reply, and another text or form as another", async () => {
    replyApi(() => stored());
    const other = "99999999-2222-4333-8444-555555555555";

    await sendReply(TICKET_ID, START, replyForm("Hello"));
    await sendReply(TICKET_ID, START, replyForm("  Hello  ")); // a second click after a timeout
    await sendReply(TICKET_ID, START, replyForm("Hello!"));
    await sendReply(TICKET_ID, START, replyForm("Hello", other));

    const keys = [0, 1, 2, 3].map(keyOf);
    expect(keys.every((key) => key !== null && isUuid(key))).toBe(true);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[0]);
    expect(keys[3]).not.toBe(keys[0]);
    // Never the nonce itself, nor anything the text can be read from.
    expect(keys).not.toContain(NONCE);
  });

  it("makes the same words on another ticket another reply (the key holds the ticket)", async () => {
    const elsewhere = "1f3a5c1e-1111-4222-8333-944455556666";
    const there = `/v1/admin/support/tickets/${elsewhere}/replies`;
    fetchMock.mockImplementation(
      routeFetch({ "/v1/auth/me": () => me("agent"), [REPLIES]: stored, [there]: stored }),
    );

    await sendReply(TICKET_ID, START, replyForm("Hello"));
    await sendReply(elsewhere, START, replyForm("Hello"));

    const key = (path: string) =>
      new Headers(requestsTo(fetchMock.mock.calls, path)[0]?.init?.headers).get("Idempotency-Key");
    expect(isUuid(key(there) ?? "")).toBe(true);
    expect(key(there)).not.toBe(key(REPLIES));
  });

  it.each([
    [429, "ticket_reply_limit", "ticket_limit", null],
    [429, "staff_reply_limit", "staff_limit", null],
    [429, "support_reply_daily_cap", "daily_cap", null],
    [429, "rate_limited", "unavailable", null],
    [409, "no_recipient", "no_recipient", null],
    [409, "idempotency_key_reused", "unavailable", null],
    [422, "validation_error", "invalid", null],
    [404, "ticket_not_found", "not_found", { denied: true }],
    [403, "forbidden", "forbidden", { denied: true }],
    [401, "invalid_token", "unavailable", { denied: true }],
    [500, "internal_error", "unavailable", { status: null }],
  ] as const)(
    "keeps the text and the nonce when the API refuses (%i %s)",
    async (status, code, error, since) => {
      replyApi(() => refusal(status, code));

      const state = await sendReply(TICKET_ID, { ...START, sent: 1 }, replyForm("  as typed "));

      // The same nonce: the same text sent again is the same reply to the API.
      expect(state).toEqual({
        error,
        sent: 1,
        email: null,
        replyId: null,
        nonce: NONCE,
        text: "  as typed ",
        since,
      });
      // A refusal that says why stored nothing. One that does not may have stored the reply:
      // the thread is read again (not the list: nothing is known to have changed). So is it
      // when nobody is left to answer (the page then has no form and says why), and when the
      // ticket is not to be shown any more.
      expect(revalidatePath.mock.calls.map(([path]) => path)).toEqual(
        since || error === "unavailable" || error === "no_recipient"
          ? [`/admin/support/${TICKET_ID}`]
          : [],
      );
    },
  );

  it("keeps the text when the API cannot be reached", async () => {
    replyApi(() => {
      throw new TypeError("fetch failed");
    });

    const state = await sendReply(TICKET_ID, START, replyForm("Hello"));

    expect(state).toEqual({
      ...START,
      error: "unavailable",
      text: "Hello",
      since: { status: null },
    });
    // The reply may have been stored before the answer was lost: the thread is read again.
    expect(revalidatePath.mock.calls.map(([path]) => path)).toEqual([
      `/admin/support/${TICKET_ID}`,
    ]);
  });

  it.each([
    ["a blank reply", "  \n ", TICKET_ID, "blank"],
    ["no text at all", null, TICKET_ID, "blank"],
    ["a reply over the longest", "x".repeat(REPLY_MAX_LENGTH + 1), TICKET_ID, "too_long"],
    ["an id that is not a UUID", "Hello", "not-a-uuid", "unavailable"],
    ["an id with a path in it", "Hello", `${TICKET_ID}/../../auth/logout`, "unavailable"],
  ] as const)("refuses %s before anything is asked", async (_, body, ticketId, error) => {
    replyApi(() => stored());

    const state = await sendReply(ticketId, START, replyForm(body));

    expect(state).toEqual({ ...START, error, text: body ?? "" });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("sends a reply of the longest length, spaces around it not counted", async () => {
    replyApi(() => stored());

    const state = await sendReply(TICKET_ID, START, replyForm(` ${"x".repeat(REPLY_MAX_LENGTH)} `));

    expect(state.error).toBeNull();
    const [request] = requestsTo(fetchMock.mock.calls, REPLIES);
    expect(JSON.parse(String(request?.init?.body)).body).toHaveLength(REPLY_MAX_LENGTH);
  });

  it("counts each line break once, as the field does, though the form posts it as CRLF", async () => {
    replyApi(() => stored());
    const typed = Array.from({ length: 20 }, () => "x".repeat(99)).join("\n");
    expect(typed).toHaveLength(REPLY_MAX_LENGTH - 1);

    const state = await sendReply(TICKET_ID, START, replyForm(typed.replaceAll("\n", "\r\n")));

    expect(state.error).toBeNull();
    const [request] = requestsTo(fetchMock.mock.calls, REPLIES);
    expect(JSON.parse(String(request?.init?.body)).body).toBe(typed);
  });

  it.each([["not-a-uuid"], [null]])(
    "makes a nonce of its own when the form sent none it can use (%s)",
    async (nonce) => {
      replyApi(() => refusal(500, "internal_error"));

      const state = await sendReply(TICKET_ID, START, replyForm("Hello", nonce));

      expect(isUuid(state.nonce)).toBe(true);
      expect(isUuid(keyOf(0) ?? "")).toBe(true);
    },
  );

  it("never writes the reply's text to a log, stored or refused", async () => {
    const logs = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation(() => {}),
    );
    replyApi(() => stored());
    await sendReply(TICKET_ID, START, replyForm("a private word"));
    replyApi(() => refusal(500, "internal_error"));
    await sendReply(TICKET_ID, START, replyForm("a private word"));

    for (const log of logs) {
      expect(JSON.stringify(log.mock.calls)).not.toContain("private");
      log.mockRestore();
    }
  });
});

describe("resendReply (#776)", () => {
  it("asks the API for a new try, with the staff token and no body", async () => {
    replyApi(() => stored("sent", 200));

    const state = await resendReply(TICKET_ID, REPLY_ID);

    expect(state).toEqual({
      error: null,
      email: "sent",
      since: { status: "in_progress", emails: { [REPLY_ID]: "sent" } },
    });
    expect(paths()).toEqual(["/v1/auth/me", RESEND]);
    const [request] = requestsTo(fetchMock.mock.calls, RESEND);
    expect(request?.init?.method).toBe("POST");
    // Never "a second copy is acceptable": the page has no button that says so.
    expect(request?.init?.body).toBeUndefined();
    expect(new Headers(request?.init?.headers).get("Authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    expect(revalidatePath.mock.calls.map(([path]) => path)).toEqual([
      `/admin/support/${TICKET_ID}`,
    ]);
  });

  it("says when the new try was not delivered either", async () => {
    replyApi(() => stored("failed", 200));

    expect(await resendReply(TICKET_ID, REPLY_ID)).toEqual({
      error: null,
      email: "failed",
      since: { status: "in_progress", emails: { [REPLY_ID]: "failed" } },
    });
  });

  it.each([
    [409, "reply_attempt_limit", "attempt_limit"],
    // What became of the email, and only that: the ticket's status is not in a refusal.
    [409, "reply_already_sent", "already_sent", { emails: { [REPLY_ID]: "sent" } }],
    [409, "reply_sending", "sending", { emails: { [REPLY_ID]: "sending" } }],
    [409, "reply_unconfirmed", "unconfirmed", { emails: { [REPLY_ID]: "unconfirmed" } }],
    [409, "no_recipient", "no_recipient"],
    [429, "staff_reply_limit", "staff_limit"],
    [429, "support_reply_daily_cap", "daily_cap"],
    [404, "reply_not_found", "not_found", { denied: true }],
    [403, "forbidden", "forbidden", { denied: true }],
    [401, "invalid_token", "unavailable", { denied: true }],
    [422, "validation_error", "unavailable"],
    // Nobody knows whether it went out.
    [500, "internal_error", "unavailable", { emails: { [REPLY_ID]: null } }],
    [503, "busy", "unavailable", { emails: { [REPLY_ID]: null } }],
  ] as const)(
    "says why the API refused (%i %s), and reads the reply again",
    async (status, code, error, since: Since | null = null) => {
      replyApi(() => refusal(status, code));

      expect(await resendReply(TICKET_ID, REPLY_ID)).toEqual({ error, email: null, since });
      // It may have gone out meanwhile: the page reads the ticket again either way.
      expect(revalidatePath.mock.calls.map(([path]) => path)).toEqual([
        `/admin/support/${TICKET_ID}`,
      ]);
    },
  );

  it.each([
    ["a ticket id that is not a UUID", "not-a-uuid", REPLY_ID],
    ["a reply id that is not a UUID", TICKET_ID, ".."],
    ["a reply id with a path in it", TICKET_ID, `${REPLY_ID}/../../../../auth/logout`],
  ])("refuses %s before anything is asked", async (_, ticketId, replyId) => {
    replyApi(() => stored());

    expect(await resendReply(ticketId, replyId)).toEqual({
      error: "unavailable",
      email: null,
      since: null,
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(revalidatePath).not.toHaveBeenCalled();
  });
});
