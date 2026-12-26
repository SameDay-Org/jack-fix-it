import { apiDelete, apiGet, apiPost } from "../client";
import { ApiError, NetworkError, SessionExpiredError } from "../errors";
import { login, sessionGeneration, sessionStore } from "../session";
import {
  API_ORIGIN,
  authResponse,
  callHeader,
  callsTo,
  configMock,
  deferred,
  errorResponse,
  heldBody,
  installFetchMock,
  jsonResponse,
  neverAnswers,
  user,
  watchConsole,
  type FetchMock,
} from "./helpers";

jest.mock("../config", () => jest.requireActual("./helpers").configMock);
jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock);

/** A string that reached the client at runtime, typed as a GET path without parameters. */
const asPath = (url: string) => url as "/v1/auth/me";

let fetchMock: FetchMock;
let consoleWatch: ReturnType<typeof watchConsole>;

beforeEach(() => {
  fetchMock = installFetchMock();
  consoleWatch = watchConsole();
});

afterEach(() => {
  consoleWatch.assertNoTokenLogged();
  consoleWatch.restore();
  jest.useRealTimers();
});

describe("apiGet / apiPost", () => {
  it("parses typed JSON on 2xx", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { status: "ok" }));

    const body = await apiGet("/health");

    expect(body.status).toBe("ok");
    const call = fetchMock.mock.calls[0];
    expect(call[0]).toBe(`${API_ORIGIN}/health`);
    expect(call[1]?.method).toBe("GET");
    expect(callHeader(call, "Accept")).toBe("application/json");
    expect(callHeader(call, "Authorization")).toBeUndefined();
  });

  it("handles 204 with no body", async () => {
    const response = jsonResponse(204);
    const [json, text] = [jest.spyOn(response, "json"), jest.spyOn(response, "text")];
    fetchMock.mockResolvedValue(response);

    await expect(
      apiPost("/v1/auth/logout", { refresh_token: "refresh-x" }),
    ).resolves.toBeUndefined();

    expect(json).not.toHaveBeenCalled();
    expect(text).not.toHaveBeenCalled();
    expect(callHeader(fetchMock.mock.calls[0], "Content-Type")).toBe("application/json");
  });

  it("handles a 202 with no body (an accepted request, like the SMS code send)", async () => {
    fetchMock.mockResolvedValue(jsonResponse(202));

    await expect(
      apiPost("/v1/auth/phone/send", { phone: "+14155550123" }),
    ).resolves.toBeUndefined();
  });

  it("a 202 whose body is not empty and not JSON is a malformed answer, not an acceptance", async () => {
    fetchMock.mockResolvedValue({
      status: 202,
      ok: true,
      text: async () => "{broken",
      json: async () => {
        throw new SyntaxError("invalid JSON");
      },
    } as unknown as Response);

    await expect(apiPost("/v1/auth/phone/send", { phone: "+13055550123" })).rejects.toBeInstanceOf(
      SyntaxError,
    );
  });

  it("malformed JSON on a 200 is rejected too", async () => {
    fetchMock.mockResolvedValue({
      status: 200,
      ok: true,
      text: async () => "{broken",
      json: async () => {
        throw new SyntaxError("invalid JSON");
      },
    } as unknown as Response);

    await expect(apiGet("/health")).rejects.toBeInstanceOf(SyntaxError);
  });

  it.each([200, 201])("an empty %i is malformed too, never an acceptance", async (status) => {
    fetchMock.mockResolvedValue(jsonResponse(status));

    await expect(apiGet("/health")).rejects.toBeInstanceOf(SyntaxError);
  });

  it.each([400, 409, 429, 500])(
    "an empty %i is an ApiError, never an acceptance",
    async (status) => {
      fetchMock.mockResolvedValue(jsonResponse(status));

      await expect(apiPost("/v1/auth/phone/send", { phone: "+13055550123" })).rejects.toMatchObject(
        {
          name: "ApiError",
          status,
        },
      );
    },
  );

  it("parses a 202 that does carry JSON", async () => {
    fetchMock.mockResolvedValue(jsonResponse(202, { status: "ok" }));

    await expect(apiGet("/health")).resolves.toEqual({ status: "ok" });
  });

  it("throws ApiError with the contract code on 4xx", async () => {
    fetchMock.mockResolvedValue(errorResponse(404, "not_found"));

    await expect(apiGet("/health")).rejects.toMatchObject({
      name: "ApiError",
      status: 404,
      code: "not_found",
    });
  });

  it("reports a 5xx without a contract body as ApiError with no code", async () => {
    fetchMock.mockResolvedValue(jsonResponse(503));

    await expect(apiGet("/health")).rejects.toEqual(new ApiError(503, undefined));
  });

  it("throws NetworkError on timeout", async () => {
    jest.useFakeTimers();
    fetchMock.mockImplementation(neverAnswers);

    const request = apiGet("/health");
    const outcome = expect(request).rejects.toMatchObject({ name: "NetworkError", timedOut: true });
    await jest.advanceTimersByTimeAsync(15_000);

    await outcome;
  });

  it("throws NetworkError when the network fails", async () => {
    fetchMock.mockRejectedValue(new TypeError("Network request failed"));

    await expect(apiGet("/health")).rejects.toBeInstanceOf(NetworkError);
    await expect(apiGet("/health")).rejects.toMatchObject({ timedOut: false });
  });

  it("a pre-aborted request sends nothing", async () => {
    const cancelled = new AbortController();
    cancelled.abort();

    await expect(apiGet("/health", { signal: cancelled.signal })).rejects.toMatchObject({
      name: "AbortError",
    });

    sessionStore.setState({
      status: "signedIn",
      user,
      accessToken: "access-1",
      accessTokenExpiresAt: Date.now() + 900_000,
      cleanupPending: false,
    });
    await expect(
      apiGet("/v1/auth/me", { auth: true, signal: cancelled.signal }),
    ).rejects.toMatchObject({
      name: "AbortError",
    });

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("never sends Authorization to another host", async () => {
    sessionStore.setState({
      status: "signedIn",
      user,
      accessToken: "access-1",
      accessTokenExpiresAt: Date.now() + 900_000,
      cleanupPending: false,
    });

    await expect(apiGet(asPath("https://evil.invalid/v1/auth/me"), { auth: true })).rejects.toThrow(
      /outside the configured API host/,
    );
    await expect(apiGet(asPath("//evil.invalid/v1/auth/me"), { auth: true })).rejects.toThrow(
      /outside the configured API host/,
    );

    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("the timeout runs until the body is read (#933)", () => {
  const { timeoutMs } = configMock.apiConfig;
  const healthy = () => jsonResponse(200, { status: "ok" });

  /** The signal the request itself was sent with. */
  const sentSignal = () => fetchMock.mock.calls[0][1]?.signal;

  /** Follows `request`: whether it has ended, and what it threw. */
  function watch(request: Promise<unknown>) {
    const seen: { ended: boolean; error?: unknown } = { ended: false };
    request.then(
      () => (seen.ended = true),
      (error: unknown) => Object.assign(seen, { ended: true, error }),
    );
    return seen;
  }

  beforeEach(() => jest.useFakeTimers());

  it.each([200, 201, 202])(
    "a %i whose headers arrive and whose body stalls: the NetworkError of a timeout, on time, and the request is aborted",
    async (status) => {
      fetchMock.mockImplementation(async (_url, init) =>
        heldBody(jsonResponse(status, { status: "ok" }), init),
      );

      const request = watch(apiGet("/health"));
      await jest.advanceTimersByTimeAsync(timeoutMs - 1);
      expect(request.ended).toBe(false);
      expect(sentSignal()?.aborted).toBe(false);
      await jest.advanceTimersByTimeAsync(1);

      expect(request.error).toBeInstanceOf(NetworkError);
      expect(request.error).toMatchObject({ timedOut: true, cause: { name: "AbortError" } });
      expect(sentSignal()?.aborted).toBe(true);
      expect(jest.getTimerCount()).toBe(0);
    },
  );

  it("is one timeout for the whole request: headers that come late leave the body what is left", async () => {
    fetchMock.mockImplementation(async (_url, init) => {
      await new Promise((resolve) => setTimeout(resolve, timeoutMs - 1_000));
      return heldBody(healthy(), init);
    });

    const request = watch(apiGet("/health"));
    await jest.advanceTimersByTimeAsync(timeoutMs - 1);
    expect(request.ended).toBe(false);
    await jest.advanceTimersByTimeAsync(1);

    expect(request.error).toMatchObject({ name: "NetworkError", timedOut: true });
  });

  it("a slow body that ends in time is the answer", async () => {
    const body = deferred<void>();
    fetchMock.mockImplementation(async (_url, init) => heldBody(healthy(), init, body.promise));

    const request = apiGet("/health");
    await jest.advanceTimersByTimeAsync(timeoutMs - 1);
    body.resolve();

    await expect(request).resolves.toEqual({ status: "ok" });
    expect(jest.getTimerCount()).toBe(0);
    await jest.advanceTimersByTimeAsync(timeoutMs);
    expect(sentSignal()?.aborted).toBe(false);
  });

  // The server's refusal is known from the headers: a 401 ends a session, a 429 stops the revokes.
  it.each([400, 401, 403, 404, 409, 422, 429, 500, 503])(
    "a %i whose body stalls is still that ApiError, with its headers and nothing of its body, once the time is up",
    async (status) => {
      fetchMock.mockImplementation(async (_url, init) =>
        heldBody(
          jsonResponse(
            status,
            { error: { code: "never_read", fee_rate_bps: 2500 } },
            { "Retry-After": "30" },
          ),
          init,
        ),
      );

      const request = watch(apiGet("/health"));
      await jest.advanceTimersByTimeAsync(timeoutMs - 1);
      expect(request.ended).toBe(false);
      await jest.advanceTimersByTimeAsync(1);

      expect(request.error).toBeInstanceOf(ApiError);
      const error = request.error as ApiError;
      expect(error.status).toBe(status);
      expect(error.header("Retry-After")).toBe("30");
      expect(error.code).toBeUndefined();
      expect(error.integer("fee_rate_bps")).toBeNull();
      expect(jest.getTimerCount()).toBe(0);
    },
  );

  it("an error answer whose slow body ends in time keeps its code and its numbers", async () => {
    const body = deferred<void>();
    const refusal = jsonResponse(409, { error: { code: "fee_rate_changed", fee_rate_bps: 2500 } });
    fetchMock.mockImplementation(async (_url, init) => heldBody(refusal, init, body.promise));

    const request = watch(apiGet("/health"));
    await jest.advanceTimersByTimeAsync(timeoutMs - 1);
    body.resolve();
    await jest.advanceTimersByTimeAsync(0);

    expect(request.error).toMatchObject({ status: 409, code: "fee_rate_changed" });
    expect((request.error as ApiError).integer("fee_rate_bps")).toBe(2500);
  });

  it.each<[string, () => Response | Promise<Response>]>([
    ["an answer", healthy],
    ["a 204", () => jsonResponse(204)],
    ["an empty 202", () => jsonResponse(202)],
    ["an answer that is not JSON", () => jsonResponse(200)],
    ["an error answer", () => errorResponse(404, "not_found")],
    ["an error answer without the contract's body", () => jsonResponse(503)],
    ["no network", () => Promise.reject(new TypeError("Network request failed"))],
  ])("after %s no timer is left, nor a hold on the caller's signal", async (_, answer) => {
    const caller = new AbortController();
    fetchMock.mockImplementation(async () => answer());

    const request = watch(apiGet("/health", { signal: caller.signal }));
    await jest.advanceTimersByTimeAsync(0);

    expect(request.ended).toBe(true);
    expect(jest.getTimerCount()).toBe(0);
    caller.abort();
    expect(sentSignal()?.aborted).toBe(false);
  });

  it.each<[string, (url: string, init?: RequestInit) => Promise<Response>]>([
    ["before the headers", neverAnswers],
    ["while the body is read", async (_url, init) => heldBody(healthy(), init)],
  ])("a caller that cancels %s gets its abort back at once", async (_, serve) => {
    const caller = new AbortController();
    fetchMock.mockImplementation(serve);

    const request = watch(apiGet("/health", { signal: caller.signal }));
    await jest.advanceTimersByTimeAsync(1_000);
    expect(request.ended).toBe(false);
    caller.abort();
    await jest.advanceTimersByTimeAsync(0);

    expect(request.error).toMatchObject({ name: "AbortError" });
    expect(sentSignal()?.aborted).toBe(true);
    expect(jest.getTimerCount()).toBe(0);
  });

  it("a caller that cancels while an error body is read is not held until the timeout", async () => {
    const caller = new AbortController();
    fetchMock.mockImplementation(async (_url, init) =>
      heldBody(errorResponse(503, "never_read"), init),
    );

    const request = watch(apiGet("/health", { signal: caller.signal }));
    await jest.advanceTimersByTimeAsync(1_000);
    expect(request.ended).toBe(false);
    caller.abort();
    await jest.advanceTimersByTimeAsync(0);

    expect(request.error).toMatchObject({ name: "ApiError", status: 503 });
    expect(jest.getTimerCount()).toBe(0);
  });
});

describe("a connection cut in the middle of the body (#935)", () => {
  const lost = new TypeError("Network request failed");

  /** The headers of `answer` arrive, and a read of its body fails: the connection is gone. */
  const cutBody = (answer: Response) =>
    fetchMock.mockImplementation(async (_url, init) =>
      heldBody(answer, init, Promise.reject(lost)),
    );

  beforeEach(() => jest.useFakeTimers());

  it.each([200, 201, 202])(
    "a %i whose body is cut is no answer: the same error as with no connection, and it is sent once",
    async (status) => {
      fetchMock.mockRejectedValue(lost);
      const refused = await apiPost("/v1/auth/phone/send", { phone: "+13055550123" }).catch(
        (error: unknown) => error,
      );
      expect(refused).toMatchObject({ name: "NetworkError", timedOut: false, cause: lost });
      fetchMock.mockClear();

      cutBody(jsonResponse(status, { status: "ok" }));
      const cut = await apiPost("/v1/auth/phone/send", { phone: "+13055550123" }).catch(
        (error: unknown) => error,
      );

      expect(cut).toBeInstanceOf(NetworkError);
      expect(cut).toMatchObject({ timedOut: false, cause: lost });
      expect(cut).toEqual(refused);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(jest.getTimerCount()).toBe(0);
    },
  );

  // The server's refusal is known from the headers, as when the body stalls (#933).
  it.each([401, 409, 422, 429, 500, 503])(
    "a %i whose body is cut is still that ApiError, with its headers and nothing of its body",
    async (status) => {
      cutBody(errorResponse(status, "never_read", { "Retry-After": "30" }));

      const error = await apiGet("/health").catch((thrown: unknown) => thrown);

      expect(error).toBeInstanceOf(ApiError);
      expect(error).toMatchObject({ status, code: undefined });
      expect((error as ApiError).header("Retry-After")).toBe("30");
      expect(jest.getTimerCount()).toBe(0);
    },
  );
});

describe("path parameters", () => {
  const QUOTES = "/v1/requests/{request_id}/quotes";

  it("fills each one, encoded as exactly one segment", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { items: [] }));

    await apiGet(QUOTES, { params: { request_id: "a/b?c#d e" } });

    expect(fetchMock.mock.calls[0][0]).toBe(`${API_ORIGIN}/v1/requests/a%2Fb%3Fc%23d%20e/quotes`);
  });

  it("puts query values on the URL, encoded, and leaves undefined ones out", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { items: [], next_cursor: null }));

    await apiGet("/v1/pros/me/opportunities", {
      query: { limit: 20, cursor: undefined },
    });
    await apiGet("/v1/pros/me/opportunities", {
      query: { limit: 20, cursor: "MjAyNi0xMC0yOA==&x" },
    });

    expect(fetchMock.mock.calls[0][0]).toBe(`${API_ORIGIN}/v1/pros/me/opportunities?limit=20`);
    expect(fetchMock.mock.calls[1][0]).toBe(
      `${API_ORIGIN}/v1/pros/me/opportunities?limit=20&cursor=MjAyNi0xMC0yOA%3D%3D%26x`,
    );
  });

  it.each(["..", ".", ""])("refuses %j and sends nothing", async (value) => {
    await expect(apiGet(QUOTES, { params: { request_id: value } })).rejects.toThrow(
      'Invalid value for the path parameter "request_id"',
    );

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("posts with no body and no Content-Type to a path that takes none", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, {}));

    await apiPost("/v1/requests/{request_id}/quotes/{quote_id}/accept", undefined, {
      params: { request_id: "r-1", quote_id: "q-1" },
    });

    const call = fetchMock.mock.calls[0];
    expect(call[0]).toBe(`${API_ORIGIN}/v1/requests/r-1/quotes/q-1/accept`);
    expect(call[1]?.method).toBe("POST");
    expect(call[1]?.body).toBeUndefined();
    expect(callHeader(call, "Content-Type")).toBeUndefined();
  });

  it("sends an Idempotency-Key only with a POST that carries one", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, {}));
    const params = { request_id: "r-1", quote_id: "q-1" };
    const key = "6f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b";

    await apiPost("/v1/requests/{request_id}/quotes/{quote_id}/accept", undefined, {
      params,
      idempotencyKey: key,
    });
    await apiPost("/v1/requests/{request_id}/quotes/{quote_id}/accept", undefined, { params });

    expect(callHeader(fetchMock.mock.calls[0], "Idempotency-Key")).toBe(key);
    expect(callHeader(fetchMock.mock.calls[1], "Idempotency-Key")).toBeUndefined();
  });

  it("deletes with no body, and a 204 answers undefined", async () => {
    fetchMock.mockResolvedValue(jsonResponse(204));

    const answer = await apiDelete("/v1/addresses/{address_id}", undefined, {
      params: { address_id: "a/1" },
    });

    const call = fetchMock.mock.calls[0];
    expect(answer).toBeUndefined();
    expect(call[0]).toBe(`${API_ORIGIN}/v1/addresses/a%2F1`);
    expect(call[1]?.method).toBe("DELETE");
    expect(call[1]?.body).toBeUndefined();
    expect(callHeader(call, "Content-Type")).toBeUndefined();
  });

  // Signed in, with a value as a deep link could hand it over: the bearer token goes with the
  // request only because the final URL is on the configured host, so each one must stay there.
  describe("signed in, a crafted value stays one segment on the configured host", () => {
    const ACCEPT = "/v1/requests/{request_id}/quotes/{quote_id}/accept";

    beforeEach(() => {
      sessionStore.setState({
        status: "signedIn",
        user,
        accessToken: "access-1",
        accessTokenExpiresAt: Date.now() + 900_000,
        cleanupPending: false,
      });
      fetchMock.mockResolvedValue(jsonResponse(200, { items: [] }));
    });

    it.each([
      ["an encoded slash", "a%2Fb", "a%252Fb"],
      ["an encoded dot-dot", "%2e%2e", "%252e%252e"],
      ["a backslash", "a\\b", "a%5Cb"],
      ["Unicode", "ñandú 日本", "%C3%B1and%C3%BA%20%E6%97%A5%E6%9C%AC"],
      [
        "an absolute URL",
        "https://evil.invalid/v1/auth/me",
        "https%3A%2F%2Fevil.invalid%2Fv1%2Fauth%2Fme",
      ],
      [
        "a protocol-relative URL",
        "//evil.invalid/v1/auth/me",
        "%2F%2Fevil.invalid%2Fv1%2Fauth%2Fme",
      ],
    ])("%s", async (_, value, segment) => {
      await apiGet(QUOTES, { auth: true, params: { request_id: value } });
      await apiPost(ACCEPT, undefined, {
        auth: true,
        params: { request_id: value, quote_id: "q-1" },
      });

      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(fetchMock.mock.calls[0][0]).toBe(`${API_ORIGIN}/v1/requests/${segment}/quotes`);
      expect(fetchMock.mock.calls[1][0]).toBe(
        `${API_ORIGIN}/v1/requests/${segment}/quotes/q-1/accept`,
      );
      for (const call of fetchMock.mock.calls) {
        expect(new URL(call[0]).origin).toBe(API_ORIGIN);
        expect(callHeader(call, "Authorization")).toBe("Bearer access-1");
      }
    });

    it("refuses an omitted parameter and sends nothing", async () => {
      // What a runtime caller could pass past the types: one of the path's parameters missing.
      const params = { quote_id: "q-1" } as { request_id: string; quote_id: string };

      await expect(apiPost(ACCEPT, undefined, { auth: true, params })).rejects.toThrow(
        'Invalid value for the path parameter "request_id"',
      );
      await expect(apiGet(QUOTES, { auth: true, params })).rejects.toThrow(
        'Invalid value for the path parameter "request_id"',
      );

      expect(fetchMock).not.toHaveBeenCalled();
    });

    it("ignores a harmless extra parameter", async () => {
      // A runtime caller's extra key is neither a segment nor a query string.
      const params = { request_id: "r-1", quote_id: "q-1", extra: "../?x=1" };

      await apiPost(ACCEPT, undefined, { auth: true, params });

      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(fetchMock.mock.calls[0][0]).toBe(`${API_ORIGIN}/v1/requests/r-1/quotes/q-1/accept`);
      expect(callHeader(fetchMock.mock.calls[0], "Authorization")).toBe("Bearer access-1");
    });
  });
});

describe("a call pinned to a session generation (#292 Vault B1)", () => {
  const second = { ...user, id: "22222222-2222-4222-8222-222222222222" };

  beforeEach(() => {
    sessionStore.setState({
      status: "signedIn",
      user,
      accessToken: "access-1",
      accessTokenExpiresAt: Date.now() + 900_000,
      cleanupPending: false,
    });
    fetchMock.mockImplementation(async (url) =>
      url.endsWith("/v1/auth/login")
        ? jsonResponse(200, { ...authResponse(2), user: second })
        : jsonResponse(200, { items: [] }),
    );
  });

  it("is sent with its own session's token while that session is current", async () => {
    await apiGet("/v1/addresses", { auth: true, generation: sessionGeneration() });

    expect(callHeader(callsTo(fetchMock, "/v1/addresses")[0], "Authorization")).toBe(
      "Bearer access-1",
    );
  });

  it("sends nothing once another sign-in replaced its session, where an unpinned call would", async () => {
    const pinned = sessionGeneration();
    await login({ email: second.email, password: "synthetic test password" });

    const refused = await apiGet("/v1/addresses", { auth: true, generation: pinned }).catch(
      (error: unknown) => error,
    );
    expect(refused).toBeInstanceOf(SessionExpiredError);
    expect(refused).toMatchObject({ reason: "superseded" });
    expect(callsTo(fetchMock, "/v1/addresses")).toHaveLength(0);

    await apiGet("/v1/addresses", { auth: true });
    expect(callHeader(callsTo(fetchMock, "/v1/addresses")[0], "Authorization")).toBe(
      "Bearer access-2",
    );
  });
});
