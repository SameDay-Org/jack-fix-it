import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The visitor's request headers, as next/headers gives them to an action.
const { request } = vi.hoisted(() => ({ request: { headers: new Headers() } }));
vi.mock("next/headers", () => ({ headers: async () => request.headers }));

import { sendSupportMessage } from "./actions";
import { MESSAGE_MAX_LENGTH, NAME_MAX_LENGTH } from "./fields";
import type { SupportInput } from "./types";

const fetchMock = vi.fn<typeof fetch>();
const WEB_KEY = "web-service-key-for-tests-0123456789";
const TICKETS = "http://api.test.invalid:8000/v1/support/public-tickets";

function apiError(status: number, code: string): Response {
  return Response.json({ error: { code, message: "raw API words" } }, { status });
}

function created(): Response {
  return Response.json(
    {
      id: "7d0b6a0e-1f7e-4c55-9c2a-6a3b1f0e2d11",
      status: "open",
      created_at: "2026-12-17T12:00:00Z",
    },
    { status: 201 },
  );
}

function input(patch: Partial<SupportInput> = {}): SupportInput {
  return {
    name: "  Ana Probe ",
    email: " Ana@Example.com ",
    topic: "payment",
    message: "  My card was charged twice.\n<b>Help</b>  ",
    website: "",
    locale: "es",
    ...patch,
  };
}

/** The one call to the API: its URL, headers and body. */
function sent(): { url: string; headers: Headers; body: unknown } {
  const [url, init] = fetchMock.mock.calls[0] ?? [];
  return {
    url: String(url),
    headers: new Headers(init?.headers),
    body: JSON.parse(String(init?.body)),
  };
}

beforeEach(() => {
  vi.stubEnv("SUPPORT_FORM_ENABLED", "true");
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubEnv("WEB_SERVICE_KEY", WEB_KEY);
  vi.stubEnv("CLIENT_IP_HEADER", "x-forwarded-for");
  // The edge appended the visitor's address last; what the client put before it is ignored.
  request.headers = new Headers({ "x-forwarded-for": "6.6.6.6, 203.0.113.7" });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  fetchMock.mockReset();
});

describe("sendSupportMessage (#644)", () => {
  it("opens a ticket with the fields trimmed, the page's language, the web key and the visitor's address", async () => {
    fetchMock.mockResolvedValue(created());

    await expect(sendSupportMessage(input())).resolves.toEqual({ kind: "sent" });

    const call = sent();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(call.url).toBe(TICKETS);
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(call.body).toEqual({
      name: "Ana Probe",
      email: "ana@example.com",
      topic: "payment",
      message: "My card was charged twice.\n<b>Help</b>",
      website: "",
      locale: "es",
    });
    expect(call.headers.get("x-jfi-web-key")).toBe(WEB_KEY);
    expect(call.headers.get("x-jfi-client-ip")).toBe("203.0.113.7");
  });

  it("sends a filled trap field as typed: the API answers as usual and stores nothing", async () => {
    fetchMock.mockResolvedValue(created());

    await expect(sendSupportMessage(input({ website: "https://spam.example" }))).resolves.toEqual({
      kind: "sent",
    });
    expect(sent().body).toMatchObject({ website: "https://spam.example" });
  });

  it("takes English for a language it does not know", async () => {
    fetchMock.mockResolvedValue(created());
    await sendSupportMessage(input({ locale: "fr" as SupportInput["locale"] }));
    expect(sent().body).toMatchObject({ locale: "en" });
  });

  it("forwards no address without CLIENT_IP_HEADER", async () => {
    vi.stubEnv("CLIENT_IP_HEADER", "");
    fetchMock.mockResolvedValue(created());
    await sendSupportMessage(input());
    expect(sent().headers.get("x-jfi-client-ip")).toBeNull();
  });

  it.each([
    ["an empty name", { name: "   " }],
    ["a name too long", { name: "a".repeat(NAME_MAX_LENGTH + 1) }],
    ["an invalid email", { email: "ana@example" }],
    ["an email too long", { email: `${"a".repeat(250)}@example.com` }],
    ["an unknown topic", { topic: "billing" }],
    ["no topic", { topic: "" }],
    ["a blank message", { message: " \n " }],
    ["a message too long", { message: "a".repeat(MESSAGE_MAX_LENGTH + 1) }],
    ["a trap field that is not text", { website: 1 as unknown as string }],
  ])("refuses %s without calling the API", async (_, patch) => {
    await expect(sendSupportMessage(input(patch))).resolves.toEqual({
      kind: "error",
      error: "invalid",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("takes the longest name and message", async () => {
    fetchMock.mockResolvedValue(created());
    await expect(
      sendSupportMessage(
        input({ name: "a".repeat(NAME_MAX_LENGTH), message: "m".repeat(MESSAGE_MAX_LENGTH) }),
      ),
    ).resolves.toEqual({ kind: "sent" });
  });

  it.each([
    [422, "validation_error", "invalid"],
    [429, "rate_limited", "rate_limited"],
    [503, "service_unavailable", "unavailable"],
    [500, "internal_error", "unavailable"],
    [400, "bad_request", "unavailable"],
  ] as const)(
    "answers a %i (%s) with its own outcome only, never the API's words",
    async (status, code, error) => {
      fetchMock.mockResolvedValue(apiError(status, code));

      const result = await sendSupportMessage(input());

      expect(result).toEqual({ kind: "error", error });
      expect(JSON.stringify(result)).not.toContain("raw API words");
    },
  );

  it("logs a refused web key as a setup problem, with nothing the visitor typed", async () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    fetchMock.mockResolvedValue(apiError(401, "invalid_web_key"));

    await expect(sendSupportMessage(input())).resolves.toEqual({
      kind: "error",
      error: "unavailable",
    });
    expect(log).toHaveBeenCalledWith("support_ticket_unauthorized");
    expect(JSON.stringify(log.mock.calls)).not.toMatch(/Ana|example\.com|charged/);
  });

  it("answers a network failure as unavailable", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    await expect(sendSupportMessage(input())).resolves.toEqual({
      kind: "error",
      error: "unavailable",
    });
  });

  it.each(["", "false", "TRUE", "1"])(
    "sends nothing while the form is off (SUPPORT_FORM_ENABLED=%j, Vault on #742)",
    async (value) => {
      vi.stubEnv("SUPPORT_FORM_ENABLED", value);
      fetchMock.mockResolvedValue(created());

      await expect(sendSupportMessage(input())).resolves.toEqual({
        kind: "error",
        error: "unavailable",
      });
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["unset", ""],
    ["shorter than 32 characters", "web-key-too-short"],
  ])(
    "sends nothing without this server's web key (%s), and logs a setup problem (Vault on #742)",
    async (_, key) => {
      vi.stubEnv("WEB_SERVICE_KEY", key);
      const log = vi.spyOn(console, "error").mockImplementation(() => {});
      fetchMock.mockResolvedValue(created());

      await expect(sendSupportMessage(input())).resolves.toEqual({
        kind: "error",
        error: "unavailable",
      });
      expect(fetchMock).not.toHaveBeenCalled();
      expect(log).toHaveBeenCalledWith("support_web_key_missing");
      expect(JSON.stringify(log.mock.calls)).not.toMatch(/Ana|example\.com|charged|web-key/);
    },
  );
});
