import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiGet, apiPatch, apiPost, apiPut, apiUrl } from "./api";

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

describe("apiGet", () => {
  it("returns the typed JSON body", async () => {
    fetchMock.mockResolvedValue(Response.json({ status: "ok" }));

    const body = await apiGet("/health");

    expect(body.status).toBe("ok");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe("http://api.test.invalid:8000/health");
    expect(new Headers(init?.headers).get("Accept")).toBe("application/json");
  });

  it("throws ApiError with the error code from the error contract", async () => {
    fetchMock.mockResolvedValue(
      Response.json({ error: { code: "not_found", message: "Not Found." } }, { status: 404 }),
    );

    await expect(apiGet("/health")).rejects.toMatchObject(new ApiError(404, "not_found"));
  });

  it("throws when API_INTERNAL_URL is missing", async () => {
    vi.stubEnv("API_INTERNAL_URL", "");

    await expect(apiGet("/health")).rejects.toThrow("API_INTERNAL_URL is not set");
  });

  it("throws when API_TIMEOUT_MS is missing", async () => {
    vi.stubEnv("API_TIMEOUT_MS", "");

    await expect(apiGet("/health")).rejects.toThrow("API_TIMEOUT_MS");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

const TICKET_ID = "0f3a5c1e-1111-4222-8333-944455556666";
const TICKET_PATH = "/v1/admin/support/tickets/{ticket_id}";

describe("apiUrl", () => {
  it("fills the path's placeholders and appends the query that is set", () => {
    const url = apiUrl(TICKET_PATH, {
      params: { ticket_id: TICKET_ID },
      query: { status: "open", cursor: "a b&c=d", limit: undefined, other: null },
    });

    expect(url.pathname).toBe(`/v1/admin/support/tickets/${TICKET_ID}`);
    expect([...url.searchParams]).toEqual([
      ["status", "open"],
      ["cursor", "a b&c=d"],
    ]);
  });

  it("encodes a value so it stays one path segment", () => {
    const url = apiUrl(TICKET_PATH, { params: { ticket_id: "../../auth/me?x=1#y" } });

    expect(url.pathname).toBe("/v1/admin/support/tickets/..%2F..%2Fauth%2Fme%3Fx%3D1%23y");
    expect(url.search).toBe("");
  });

  it.each([undefined, "", ".", ".."])("refuses a placeholder left as %j", (value) => {
    expect(() => apiUrl(TICKET_PATH, { params: { ticket_id: value } })).toThrow("ticket_id");
  });
});

describe("apiGet with a path parameter and a query", () => {
  it("requests the filled URL and keeps the caller's headers", async () => {
    fetchMock.mockResolvedValue(Response.json({ items: [], next_cursor: null }));

    await apiGet("/v1/admin/support/tickets", {
      headers: { Authorization: "Bearer at-1" },
      query: { status: "closed", cursor: null },
    });

    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe("http://api.test.invalid:8000/v1/admin/support/tickets?status=closed");
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer at-1");
    // The URL parts are this client's own: fetch never receives them.
    expect(init).not.toHaveProperty("query");
    expect(init).not.toHaveProperty("params");
  });
});

describe("apiPatch", () => {
  it("sends the JSON body to the filled path and returns the typed body", async () => {
    fetchMock.mockResolvedValue(Response.json({ id: TICKET_ID, status: "closed" }));

    const ticket = await apiPatch(
      TICKET_PATH,
      { status: "closed" },
      { headers: { Authorization: "Bearer at-1" }, params: { ticket_id: TICKET_ID } },
    );

    expect(ticket.status).toBe("closed");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe(`http://api.test.invalid:8000/v1/admin/support/tickets/${TICKET_ID}`);
    expect(init?.method).toBe("PATCH");
    expect(init?.cache).toBe("no-store");
    expect(JSON.parse(String(init?.body))).toEqual({ status: "closed" });
    const headers = new Headers(init?.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("Authorization")).toBe("Bearer at-1");
  });

  it("throws ApiError with the error code from the error contract", async () => {
    fetchMock.mockResolvedValue(
      Response.json({ error: { code: "ticket_not_found", message: "x" } }, { status: 404 }),
    );

    await expect(
      apiPatch(TICKET_PATH, { status: "open" }, { params: { ticket_id: TICKET_ID } }),
    ).rejects.toMatchObject(new ApiError(404, "ticket_not_found"));
  });
});

describe("apiPost", () => {
  const REQUEST_ID = "81a0f3a5-1111-4222-8333-944455556681";

  it("sends the JSON body of a path that takes one", async () => {
    fetchMock.mockResolvedValue(Response.json({ access_token: "a", refresh_token: "r" }));

    await apiPost("/v1/auth/refresh", { refresh_token: "rt" });

    const [, init] = fetchMock.mock.calls[0]!;
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ refresh_token: "rt" });
    expect(new Headers(init?.headers).get("Content-Type")).toBe("application/json");
  });

  it("sends nothing to a path that takes no body", async () => {
    fetchMock.mockResolvedValue(Response.json({ id: REQUEST_ID, assigned_agent: null }));

    const claimed = await apiPost("/v1/admin/requests/{request_id}/claim", undefined, {
      params: { request_id: REQUEST_ID },
    });

    expect(claimed).toEqual({ id: REQUEST_ID, assigned_agent: null });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe(`http://api.test.invalid:8000/v1/admin/requests/${REQUEST_ID}/claim`);
    expect(init?.body).toBeUndefined();
    expect(new Headers(init?.headers).has("Content-Type")).toBe(false);
  });

  it("sends the body of a path that can do without one, or nothing (#857)", async () => {
    const path = "/v1/admin/agents/{user_id}/deactivate";
    const init = { params: { user_id: REQUEST_ID } };
    fetchMock.mockImplementation(async () => Response.json({ id: REQUEST_ID }));

    await apiPost(path, { reason: "On leave" }, init);
    await apiPost(path, undefined, init);

    const [withBody, without] = fetchMock.mock.calls.map(([, sent]) => sent);
    expect(JSON.parse(String(withBody?.body))).toEqual({ reason: "On leave" });
    expect(without?.body).toBeUndefined();
    expect(new Headers(without?.headers).has("Content-Type")).toBe(false);
  });

  it("answers undefined for an accepted call without a body (202 or 204)", async () => {
    for (const status of [202, 204]) {
      fetchMock.mockResolvedValueOnce(new Response(null, { status }));
      const answer = await apiPost("/v1/waitlist", {
        zip_code: "00000",
        email: "a@example.com",
        locale: "en",
        source: "web",
      });
      expect(answer, String(status)).toBeUndefined();
    }
  });

  it("keeps a refusal's Retry-After in whole seconds, and no wait for anything else", async () => {
    const cases = [
      ["30", 30],
      [" 3600 ", 3600],
      ["0", null],
      ["-5", null],
      ["1.5", null],
      ["soon", null],
      ["Wed, 21 Oct 2026 07:28:00 GMT", null],
      [null, null],
    ] as const;
    for (const [header, seconds] of cases) {
      const headers = header === null ? undefined : { "Retry-After": header };
      fetchMock.mockResolvedValueOnce(
        Response.json({ error: { code: "rate_limited", message: "m" } }, { status: 429, headers }),
      );
      const refusal = await apiPost("/v1/auth/refresh", { refresh_token: "rt" }).catch(
        (error: unknown) => error,
      );
      expect(refusal, String(header)).toBeInstanceOf(ApiError);
      expect((refusal as ApiError).code).toBe("rate_limited");
      expect((refusal as ApiError).retryAfterSeconds, String(header)).toBe(seconds);
    }
  });

  it("keeps the length limit a refusal names, and only a whole number of characters (#857)", async () => {
    const cases: [limits: Record<string, unknown>, min: number | null, max: number | null][] = [
      [{ min_length: 10 }, 10, null],
      [{ max_length: 128 }, null, 128],
      [{}, null, null],
      [{ min_length: null, max_length: null }, null, null],
      [{ min_length: "10" }, null, null],
      [{ min_length: 0 }, null, null],
      [{ min_length: -1 }, null, null],
      [{ min_length: 10.5 }, null, null],
      // A sentence would have to write it as 1e+308.
      [{ min_length: 1e308 }, null, null],
      [{ max_length: { of: 128 } }, null, null],
    ];
    for (const [limits, min, max] of cases) {
      const error = { code: "validation_error", message: "m", ...limits };
      fetchMock.mockResolvedValueOnce(Response.json({ error }, { status: 422 }));
      const refusal = await apiPost("/v1/auth/refresh", { refresh_token: "rt" }).catch(
        (failure: unknown) => failure,
      );
      expect(refusal, JSON.stringify(limits)).toMatchObject({
        status: 422,
        code: "validation_error",
        minLength: min,
        maxLength: max,
      });
    }
  });

  it("reads a refusal whose code is not text, without the code", async () => {
    for (const code of ['{"toString":null}', "7", '["validation_error"]', "null", "true"]) {
      const body = `{"error":{"code":${code},"min_length":10}}`;
      fetchMock.mockResolvedValueOnce(new Response(body, { status: 422 }));
      const refusal = await apiPost("/v1/auth/refresh", { refresh_token: "rt" }).catch(
        (failure: unknown) => failure,
      );
      expect(refusal, code).toBeInstanceOf(ApiError);
      expect(refusal, code).toMatchObject({ status: 422, code: undefined, minLength: 10 });
    }
  });

  it("says no more than the status of a refusal whose body is not the error contract", async () => {
    for (const body of ["", "<html>", "null", "[]", '"text"', '{"error":null}', '{"error":"x"}']) {
      fetchMock.mockResolvedValueOnce(new Response(body, { status: 502 }));
      const refusal = await apiPost("/v1/auth/refresh", { refresh_token: "rt" }).catch(
        (failure: unknown) => failure,
      );
      expect(refusal, body).toBeInstanceOf(ApiError);
      expect(refusal, body).toMatchObject({
        status: 502,
        retryAfterSeconds: null,
        minLength: null,
        maxLength: null,
      });
    }
  });
});

describe("apiPut", () => {
  const AGENT_ID = "3c1e0f3a-2222-4333-8444-655566667777";
  const PATH = "/v1/admin/agents/{user_id}/temporary-password";
  const init = { headers: { Authorization: "Bearer at-1" }, params: { user_id: AGENT_ID } };

  it("sends the JSON body to the filled path, and reads nothing from a 204 (#857)", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));

    const answer: undefined = await apiPut(PATH, { temporary_password: "typed" }, init);

    expect(answer).toBeUndefined();
    const [url, sent] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe(
      `http://api.test.invalid:8000/v1/admin/agents/${AGENT_ID}/temporary-password`,
    );
    expect(sent?.method).toBe("PUT");
    expect(sent?.cache).toBe("no-store");
    expect(JSON.parse(String(sent?.body))).toEqual({ temporary_password: "typed" });
    const headers = new Headers(sent?.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("Authorization")).toBe("Bearer at-1");
    expect(sent).not.toHaveProperty("params");
  });

  it("returns the typed body of a path that answers with one", async () => {
    fetchMock.mockResolvedValue(Response.json({ id: AGENT_ID, permissions: ["approve_pros"] }));

    const member = await apiPut(
      "/v1/admin/agents/{user_id}/permissions/{permission}",
      { granted: true },
      { params: { user_id: AGENT_ID, permission: "approve_pros" } },
    );

    expect(member.permissions).toEqual(["approve_pros"]);
  });

  it("throws ApiError with the code and the length limit of a refusal", async () => {
    fetchMock.mockResolvedValue(
      Response.json({ error: { code: "validation_error", min_length: 10 } }, { status: 422 }),
    );

    await expect(apiPut(PATH, { temporary_password: "short" }, init)).rejects.toMatchObject(
      new ApiError(422, "validation_error", null, 10, null),
    );
  });
});
