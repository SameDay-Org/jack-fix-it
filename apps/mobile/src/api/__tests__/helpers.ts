import type { ApiSchema } from "@jack/shared";

/** The API under test, as `jest.mock("../config", () => require("./helpers").configMock)`. */
export const API_ORIGIN = "http://api.test.invalid:8000";
export const configMock = {
  apiConfig: {
    baseUrl: new URL(`${API_ORIGIN}/`),
    timeoutMs: 15_000,
    uploadTimeoutMs: 120_000,
    uploadMinBytesPerSecond: 131_072,
    passwordMinLength: 10,
  },
};

/**
 * A keyed secure store, installed with
 * `jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock)`.
 * The real store holds the refresh token and the onboarding marker (#292) under their own keys.
 */
export const REFRESH_TOKEN_KEY = "jackfixit.session.refreshToken";
export const ONBOARDING_MARKER_KEY = "jackfixit.session.onboardingUserId";
export const LANGUAGE_HINT_KEY = "jackfixit.session.languageHint";
const stored = new Map<string, string>();
export const secureStoreMock = {
  AFTER_FIRST_UNLOCK_THIS_DEVICE_ONLY: "afterFirstUnlockThisDeviceOnly",
  getItemAsync: jest.fn(async (key: string) => stored.get(key) ?? null),
  getItem: jest.fn((key: string) => stored.get(key) ?? null),
  setItemAsync: jest.fn(async (key: string, value: string) => {
    stored.set(key, value);
  }),
  deleteItemAsync: jest.fn(async (key: string) => {
    stored.delete(key);
  }),
};

export function resetSecureStore(): void {
  stored.clear();
  secureStoreMock.getItemAsync.mockClear();
  secureStoreMock.getItem.mockClear();
  secureStoreMock.setItemAsync.mockClear();
  secureStoreMock.deleteItemAsync.mockClear();
}

/** Puts a refresh token on the device, as a previous session would have. */
export function seedRefreshToken(token: string): void {
  stored.set(REFRESH_TOKEN_KEY, token);
}

export const storedRefreshToken = (): string | null => stored.get(REFRESH_TOKEN_KEY) ?? null;

/** Leaves an account in its sign-up flow on the device, as a sign-up that was not finished would. */
export function seedOnboardingMarker(userId: string): void {
  stored.set(ONBOARDING_MARKER_KEY, userId);
}

export const storedOnboardingMarker = (): string | null =>
  stored.get(ONBOARDING_MARKER_KEY) ?? null;

/** The stored session's generation and a logout's intent naming one (#768), under their keys. */
export const SESSION_GENERATION_KEY = "jackfixit.session.generation";
export const SIGN_OUT_INTENT_KEY = "jackfixit.session.signOutIntent";

/**
 * Leaves on the device what a logout the app was killed in leaves: the stored session's
 * `generation` and an intent naming `intent` (the same one, unless the test wants a stale intent).
 */
export function seedSignOutIntent(generation: string, intent: string = generation): void {
  stored.set(SESSION_GENERATION_KEY, generation);
  stored.set(SIGN_OUT_INTENT_KEY, intent);
}

/** A session stored under its own generation, as a sign-in since #768 leaves it. */
export function seedSessionGeneration(generation: string): void {
  stored.set(SESSION_GENERATION_KEY, generation);
}

export const storedSignOutIntent = (): string | null => stored.get(SIGN_OUT_INTENT_KEY) ?? null;

/** What the device holds now, for `restoreSecureStore` to put back (a process that died here). */
export const snapshotSecureStore = (): ReadonlyMap<string, string> => new Map(stored);

export function restoreSecureStore(snapshot: ReadonlyMap<string, string>): void {
  stored.clear();
  for (const [key, value] of snapshot) stored.set(key, value);
}
export const storedSessionGeneration = (): string | null =>
  stored.get(SESSION_GENERATION_KEY) ?? null;

/** The refresh tokens whose revoke the device has not seen answered (#804), under their key. */
export const REVOCATIONS_KEY = "jackfixit.session.pendingRevocations";
export const storedRevocations = (): string[] =>
  JSON.parse(stored.get(REVOCATIONS_KEY) ?? "[]") as string[];

/** The calls of a store method that targeted the refresh token's key. */
export const tokenCalls = (method: jest.Mock): unknown[][] =>
  method.mock.calls.filter(([key]: unknown[]) => key === REFRESH_TOKEN_KEY);

/** A Response stand-in with what the client reads: status, ok, headers, json() and text(). */
export function jsonResponse(
  status: number,
  body?: unknown,
  headers: Record<string, string> = {},
): Response {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(headers),
    json: async () => {
      if (body === undefined) throw new Error("no body");
      return body;
    },
    text: async () => (body === undefined ? "" : JSON.stringify(body)),
  } as unknown as Response;
}

export const errorResponse = (
  status: number,
  code: string,
  headers: Record<string, string> = {},
): Response => jsonResponse(status, { error: { code, message: code } }, headers);

export const user: ApiSchema<"UserOut"> = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "maria@example.com",
  role: "customer",
  locale: "en",
  status: "active",
  phone: null,
  phone_verified: false,
  first_name: null,
  last_name: null,
  public_code: "K7Q29MXA",
  home_city: null,
  home_state: null,
  photo: null,
  member_since: "2026-01-01",
};

/** The server's answer to register, login and refresh; `n` numbers the token pair. */
export const authResponse = (n: number): ApiSchema<"AuthResponse"> => ({
  user,
  access_token: `access-${n}`,
  refresh_token: `refresh-${n}`,
  token_type: "bearer",
  expires_in: 900,
});

type FetchCall = [string, RequestInit | undefined];
export type FetchMock = jest.Mock<Promise<Response>, FetchCall>;

/** Replaces global fetch for the test; route requests in `mockImplementation`. */
export function installFetchMock(): FetchMock {
  const mock = jest.fn<Promise<Response>, FetchCall>();
  globalThis.fetch = mock as unknown as typeof fetch;
  return mock;
}

export const callPath = ([url]: FetchCall): string => new URL(url).pathname;
export const callHeader = ([, init]: FetchCall, name: string): string | undefined =>
  (init?.headers as Record<string, string> | undefined)?.[name];
export const callBody = ([, init]: FetchCall): unknown => JSON.parse(String(init?.body));
export const callsTo = (fetchMock: FetchMock, path: string): FetchCall[] =>
  fetchMock.mock.calls.filter((call) => callPath(call) === path);

/** A fetch that never answers and rejects like the platform when its signal aborts. */
export const neverAnswers = (_url: string, init?: RequestInit): Promise<Response> =>
  new Promise((_, reject) => {
    init?.signal?.addEventListener("abort", () =>
      reject(Object.assign(new Error("Aborted"), { name: "AbortError" })),
    );
  });

/**
 * `answer` with its headers in and its body still on the way: a read of it waits for `arrives`
 * (never, when omitted) and, like the platform's, rejects when the request's signal aborts.
 */
export function heldBody(
  answer: Response,
  init?: RequestInit,
  arrives: Promise<unknown> = new Promise(() => undefined),
): Response {
  const held =
    <T>(read: () => Promise<T>) =>
    async (): Promise<T> => {
      await Promise.race([arrives, neverAnswers("", init)]);
      return read();
    };
  return { ...answer, json: held(() => answer.json()), text: held(() => answer.text()) };
}

/** A promise the test settles by hand, to order one answer against another. */
export function deferred<T>(): {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason: unknown) => void;
} {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** Lets every pending microtask and the current macrotask settle. */
export const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));

const CONSOLE_METHODS = ["log", "info", "warn", "error", "debug"] as const;

/**
 * Spies on every console method; `assertNoTokenLogged()` fails if any call mentioned a token.
 * Tokens in this suite all contain "access-" or "refresh-".
 */
export function watchConsole(): { assertNoTokenLogged: () => void; restore: () => void } {
  const spies = CONSOLE_METHODS.map((method) => jest.spyOn(console, method).mockImplementation());
  return {
    assertNoTokenLogged: () => {
      const logged = spies.flatMap((spy) => spy.mock.calls.map((args) => JSON.stringify(args)));
      expect(logged.filter((line) => /access-|refresh-/.test(line))).toEqual([]);
    },
    restore: () => spies.forEach((spy) => spy.mockRestore()),
  };
}
