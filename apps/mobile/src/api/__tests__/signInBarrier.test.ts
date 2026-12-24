import { QueryClient } from "@tanstack/react-query";

import { apiPost } from "../client";
import type { PostBody } from "../http";
import {
  attachQueryClient,
  getAccessToken,
  isCurrentGeneration,
  login,
  onSignOut,
  sessionGeneration,
  sessionStore,
} from "../session";
import {
  authResponse,
  callBody,
  callHeader,
  callPath,
  callsTo,
  deferred,
  installFetchMock,
  jsonResponse,
  REFRESH_TOKEN_KEY,
  resetSecureStore,
  secureStoreMock,
  settle,
  storedRefreshToken,
  user,
  watchConsole,
  type FetchMock,
} from "./helpers";

jest.mock("../config", () => jest.requireActual("./helpers").configMock);
jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock);

// #773: while a sign-in is being applied (its answer taken, its token on its way to the store),
// the device holds two accounts' credentials. A tap made then sends nothing, under either token.
const LOGIN = "/v1/auth/login";
const REFRESH = "/v1/auth/refresh";
const LOGOUT = "/v1/auth/logout";
const REQUESTS = "/v1/requests";
const userB = { ...user, id: "22222222-2222-4222-8222-222222222222", email: "bea@example.com" };
// What a tap on A's Review sends; its shape does not matter to the session.
const BODY_A = { description: "A's draft" } as unknown as PostBody<"/v1/requests">;
const SUPERSEDED = { name: "SessionExpiredError", reason: "superseded" };

let fetchMock: FetchMock;
let consoleWatch: ReturnType<typeof watchConsole>;
const setItem = secureStoreMock.setItemAsync.getMockImplementation();

/** Logins answer A's pair 1 and B's pair 2; a refresh answers pair 3 for A and 4 for B. */
function serve(): void {
  fetchMock.mockImplementation(async (url, init) => {
    const path = new URL(url).pathname;
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, string>) : {};
    if (path === LOGIN) {
      return jsonResponse(
        200,
        body.email === userB.email ? { ...authResponse(2), user: userB } : authResponse(1),
      );
    }
    if (path === REFRESH) {
      return jsonResponse(
        200,
        body.refresh_token === "refresh-2" ? { ...authResponse(4), user: userB } : authResponse(3),
      );
    }
    if (path === REQUESTS) return jsonResponse(201, { id: "request-1" });
    return jsonResponse(204);
  });
}

/** Holds the store's write of `token` (the next account's) until `release()`. */
function holdTokenWrite(token: string): { release: () => void } {
  const write = deferred<void>();
  secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
    if (key === REFRESH_TOKEN_KEY && value === token) await write.promise;
    await setItem?.(key, value);
  });
  return { release: () => write.resolve() };
}

const signInA = () => login({ email: user.email, password: "password-a" });
const signInB = () => login({ email: userB.email, password: "password-b" });
const sent = (path: string) =>
  callsTo(fetchMock, path).map((call) => callHeader(call, "Authorization"));

beforeEach(async () => {
  fetchMock = installFetchMock();
  resetSecureStore();
  attachQueryClient(new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } }));
  consoleWatch = watchConsole();
  serve();
  await signInA();
  fetchMock.mockClear();
});

afterEach(() => {
  if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
  consoleWatch.assertNoTokenLogged();
  consoleWatch.restore();
});

describe("a sign-in being applied (#773)", () => {
  it.each(["fresh", "at its expiry"] as const)(
    "a tap on A's screen while B's sign-in is being stored sends nothing (A's access token %s)",
    async (age) => {
      if (age === "at its expiry") sessionStore.setState({ accessTokenExpiresAt: Date.now() - 1 });
      const hold = holdTokenWrite("refresh-2");
      const signingB = signInB();
      await settle(); // B's answer is taken; its token write is held
      expect(sessionStore.getState().user?.id).toBe(user.id);

      const tap = apiPost(REQUESTS, BODY_A, { auth: true, generation: sessionGeneration() }).then(
        () => "sent",
        (error: unknown) => error,
      );
      await settle();
      hold.release();
      await signingB;

      await expect(tap).resolves.toMatchObject(SUPERSEDED);
      expect(sent(REQUESTS)).toEqual([]);
      expect(sent(REFRESH)).toEqual([]);
      expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
      expect(storedRefreshToken()).toBe("refresh-2");
    },
  );

  it("a tap pinned while B's sign-in is being stored, and sent once B is in, sends nothing", async () => {
    const before = sessionGeneration();
    const hold = holdTokenWrite("refresh-2");
    const signingB = signInB();
    await settle();
    // The tap on A's screen: the session it is pinned to is still A's, with A on screen.
    const pinned = sessionGeneration();
    try {
      expect(pinned).toBe(before);
      expect(sessionStore.getState().user?.id).toBe(user.id);
    } finally {
      // Released on a failure too: the next test's writes queue behind this one.
      hold.release();
      await signingB;
    }
    // The generation moved with B's account, in one step.
    expect(sessionGeneration()).not.toBe(before);
    expect(sessionStore.getState().user?.id).toBe(userB.id);

    // The call reaches the client only now (it waited on a compression, a picker, a queue).
    await expect(
      apiPost(REQUESTS, BODY_A, { auth: true, generation: pinned }),
    ).rejects.toMatchObject(SUPERSEDED);
    expect(sent(REQUESTS)).toEqual([]);
  });

  it("A's refresh that lands while B's sign-in is being stored is not kept: B's token stays", async () => {
    sessionStore.setState({ accessTokenExpiresAt: Date.now() - 1 });
    const answer = deferred<Response>();
    const serveRest = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((url, init) =>
      new URL(url).pathname === REFRESH
        ? answer.promise
        : (serveRest?.(url, init) as Promise<Response>),
    );
    const call = apiPost(REQUESTS, BODY_A, { auth: true, generation: sessionGeneration() }).then(
      () => "sent",
      (error: unknown) => error,
    );
    await settle(); // A's refresh is on the wire
    const hold = holdTokenWrite("refresh-2");
    const signingB = signInB();
    await settle();
    answer.resolve(jsonResponse(200, authResponse(3)));
    await settle();
    hold.release();
    await signingB;
    await settle();

    await expect(call).resolves.toMatchObject(SUPERSEDED);
    expect(sent(REQUESTS)).toEqual([]);
    expect(storedRefreshToken()).toBe("refresh-2");
    expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
    // A's rotated session is revoked, not left valid on the server.
    expect(callsTo(fetchMock, LOGOUT).map(callBody)).toContainEqual({ refresh_token: "refresh-3" });
  });

  it("A's refresh already being stored when B's answer lands is not kept: nothing is sent under it", async () => {
    sessionStore.setState({ accessTokenExpiresAt: Date.now() - 1 });
    const refreshed = holdTokenWrite("refresh-3"); // A's rotated token, on its way to the store
    const call = apiPost(REQUESTS, BODY_A, { auth: true, generation: sessionGeneration() }).then(
      () => "sent",
      (error: unknown) => error,
    );
    await settle(); // A's refresh answered; its write is held
    const signingB = signInB(); // B's answer lands; its write queues behind A's
    await settle();
    refreshed.release();
    await settle();
    await signingB;
    await settle();

    await expect(call).resolves.toMatchObject(SUPERSEDED);
    expect(sent(REQUESTS)).toEqual([]);
    expect(storedRefreshToken()).toBe("refresh-2");
    expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
    expect(callsTo(fetchMock, LOGOUT).map(callBody)).toContainEqual({ refresh_token: "refresh-3" });
  });

  it("what forgets A's data as B comes in gets no token if it asks for one", async () => {
    const asked: Promise<unknown>[] = [];
    const stop = onSignOut(() => {
      asked.push(
        getAccessToken().then(
          (token) => token,
          (error: unknown) => error,
        ),
      );
    });
    try {
      await signInB();
    } finally {
      stop();
    }

    expect(asked).toHaveLength(1);
    await expect(asked[0]).resolves.toMatchObject(SUPERSEDED);
    expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
  });

  it("a token asked for while B's sign-in is being stored is refused once B is in: A's session is no longer current then", async () => {
    const pinnedA = sessionGeneration();
    const hold = holdTokenWrite("refresh-2");
    const signingB = signInB();
    await settle(); // B's token write is held: the barrier is up
    let answered = false;
    const asked = getAccessToken().then(
      () => null,
      (error: unknown) => {
        answered = true;
        return { error, aCurrent: isCurrentGeneration(pinnedA) };
      },
    );
    await settle();
    const answeredWhileHeld = answered;
    hold.release();
    await signingB;

    expect(answeredWhileHeld).toBe(false);
    await expect(asked).resolves.toMatchObject({ error: SUPERSEDED, aCurrent: false });
  });

  it("a second sign-in answered while the first is being stored is revoked: the first answer wins", async () => {
    const hold = holdTokenWrite("refresh-2");
    const signingB = signInB();
    await settle();
    const again = signInA();
    await expect(again).rejects.toMatchObject(SUPERSEDED);
    hold.release();
    await signingB;

    expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
    expect(storedRefreshToken()).toBe("refresh-2");
    // The second answer's session, then A's, whose stored token B's write replaced (#804). This
    // server answers every login of A with pair 1.
    expect(callsTo(fetchMock, LOGOUT).map(callBody)).toEqual([
      { refresh_token: "refresh-1" },
      { refresh_token: "refresh-1" },
    ]);
    expect(fetchMock.mock.calls.map(callPath)).toEqual([LOGIN, LOGIN, LOGOUT, LOGOUT]);
  });
});

describe("forgetting A's data fails once B's token is stored (#773)", () => {
  const CLEANUP = "account-data cleanup failure";
  /** A request on A's screen, with its idempotency key: refused or sent. */
  const tapPinnedTo = (pinned: number) =>
    apiPost(REQUESTS, BODY_A, {
      auth: true,
      generation: pinned,
      idempotencyKey: "draft-a-key",
    }).then(
      () => "sent",
      (error: unknown) => error,
    );
  const signedOutWithBRevoked = () => {
    expect(sessionStore.getState()).toMatchObject({
      status: "signedOut",
      user: null,
      accessToken: null,
    });
    expect(storedRefreshToken()).toBeNull();
    expect(callsTo(fetchMock, LOGOUT).map(callBody)).toContainEqual({ refresh_token: "refresh-2" });
  };

  it("a forgetter that throws once: the device signs out, and A's queued and later taps send nothing", async () => {
    const pinnedA = sessionGeneration();
    const stop = onSignOut(() => {
      stop(); // one-shot
      throw new Error(CLEANUP);
    });
    const hold = holdTokenWrite("refresh-2");
    const signingB = signInB().then(
      () => "signed in",
      (error: unknown) => error,
    );
    await settle();
    const queued = tapPinnedTo(pinnedA); // made while B's token is on its way to the store
    hold.release();

    await expect(signingB).resolves.toMatchObject({ message: CLEANUP });
    sessionStore.setState({ accessTokenExpiresAt: Date.now() - 1 });
    const later = tapPinnedTo(pinnedA);

    await expect(queued).resolves.toMatchObject(SUPERSEDED);
    await expect(later).resolves.toMatchObject(SUPERSEDED);
    expect(sent(REQUESTS)).toEqual([]);
    expect(sent(REFRESH)).toEqual([]);
    expect(sessionGeneration()).not.toBe(pinnedA);
    signedOutWithBRevoked();
  });

  it("a forgetter that always throws: the rest still run, nothing is sent, and B can sign in again", async () => {
    const pinnedA = sessionGeneration();
    const stopFailing = onSignOut(() => {
      throw new Error(CLEANUP);
    });
    const ranAfter = jest.fn();
    const stopAfter = onSignOut(ranAfter);
    try {
      await expect(signInB()).rejects.toThrow(CLEANUP);

      expect(ranAfter).toHaveBeenCalledTimes(1);
      await expect(tapPinnedTo(pinnedA)).resolves.toMatchObject(SUPERSEDED);
      await expect(getAccessToken()).rejects.toThrow();
      expect(sent(REQUESTS)).toEqual([]);
      expect(sent(REFRESH)).toEqual([]);
      signedOutWithBRevoked();
    } finally {
      stopFailing();
      stopAfter();
    }

    await signInB();
    expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
    expect(storedRefreshToken()).toBe("refresh-2");
  });

  it("a forgetter whose async cleanup rejects: B is in, and A's tap sends nothing under B", async () => {
    const pinnedA = sessionGeneration();
    const cleanup = async (): Promise<void> => {
      await Promise.resolve();
      throw new Error(CLEANUP);
    };
    let late: Promise<unknown> | undefined;
    const stop = onSignOut(() => {
      late = cleanup().catch((error: unknown) => error);
    });
    try {
      await signInB();
    } finally {
      stop();
    }

    await expect(late).resolves.toMatchObject({ message: CLEANUP });
    expect(sessionStore.getState()).toMatchObject({ user: userB, accessToken: "access-2" });
    await expect(tapPinnedTo(pinnedA)).resolves.toMatchObject(SUPERSEDED);
    expect(sent(REQUESTS)).toEqual([]);
  });
});
