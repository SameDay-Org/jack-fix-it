import { QueryClient } from "@tanstack/react-query";

import { apiDelete } from "../client";
import {
  attachQueryClient,
  beforeSignOut,
  login,
  logout,
  onSignOut,
  refreshSession,
  restoreSession,
  sessionGeneration,
  sessionStore,
} from "../session";
import { refreshTokenStorage } from "../tokenStorage";
import {
  authResponse,
  callBody,
  callHeader,
  callsTo,
  deferred,
  errorResponse,
  installFetchMock,
  jsonResponse,
  REFRESH_TOKEN_KEY,
  resetSecureStore,
  restoreSecureStore,
  secureStoreMock,
  seedRefreshToken,
  SESSION_GENERATION_KEY,
  settle,
  snapshotSecureStore,
  storedRefreshToken,
  user,
  watchConsole,
  type FetchMock,
} from "./helpers";

jest.mock("../config", () => jest.requireActual("./helpers").configMock);
jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock);

// #804 (A), from the Vault's third round on #798: a session a sign-in replaces on the device is
// revoked (N1, and #799 N4), an account is not left on screen with nothing behind it (N2), and a
// sign-in refused once stored is off the device before the refusal is answered (N3).

const LOGIN = "/v1/auth/login";
const REFRESH = "/v1/auth/refresh";
const LOGOUT = "/v1/auth/logout";
const DEVICES = "/v1/devices";
const ACCOUNT_B: typeof user = {
  ...user,
  id: "22222222-2222-4222-8222-222222222222",
  email: "second.account@example.com",
  public_code: "B2Q29MXB",
};
const SUPERSEDED = { name: "SessionExpiredError", reason: "superseded" };

type Server = {
  /** While true, nothing reaches the server. */
  down: boolean;
  liveSessions: (account: typeof user) => number;
  /** Holds the answers to refreshes and logouts until `release()`. */
  hold: (path: typeof REFRESH | typeof LOGOUT) => { release: () => void };
};

let fetchMock: FetchMock;
let consoleWatch: ReturnType<typeof watchConsole>;
let stopTask: () => void = () => undefined;
const setItem = secureStoreMock.setItemAsync.getMockImplementation();
const getItem = secureStoreMock.getItemAsync.getMockImplementation();

/**
 * Two accounts. Each login issues a new token of its account ("refresh-a1", "refresh-b2"); a
 * refresh rotates a live token (the old one stops working), a logout revokes it, and a token that
 * is not live gets 401.
 */
function serve(): Server {
  const owners = new Map<string, typeof user>();
  const live = new Set<string>();
  const held = new Map<string, Promise<void>>();
  let pairs = 0;
  const issue = (account: typeof user, token: string): Response => {
    owners.set(token, account);
    live.add(token);
    return jsonResponse(200, {
      ...authResponse(pairs),
      user: account,
      access_token: `access-${pairs}`,
      refresh_token: token,
    });
  };
  const server: Server = {
    down: false,
    liveSessions: (account) => [...live].filter((token) => owners.get(token) === account).length,
    hold: (path) => {
      const gate = deferred<void>();
      held.set(path, gate.promise);
      return {
        release: () => {
          held.delete(path);
          gate.resolve();
        },
      };
    },
  };
  fetchMock.mockImplementation(async (url, init) => {
    if (server.down) throw new TypeError("Network request failed");
    const path = new URL(url).pathname;
    const sent = init?.body ? (JSON.parse(String(init.body)) as Record<string, string>) : {};
    await held.get(path);
    if (path === LOGIN) {
      const account = sent.email === ACCOUNT_B.email ? ACCOUNT_B : user;
      pairs += 1;
      return issue(account, `refresh-${account === user ? "a" : "b"}${pairs}`);
    }
    const token = sent.refresh_token ?? "";
    if (path === REFRESH) {
      const account = owners.get(token);
      if (!account || !live.has(token)) return errorResponse(401, "invalid_refresh_token");
      live.delete(token);
      pairs += 1;
      return issue(account, `${token}.${pairs}`);
    }
    if (path === LOGOUT) live.delete(token);
    return jsonResponse(204);
  });
  return server;
}

const signIn = (account: typeof user) =>
  login({ email: account.email, password: "fixture-password" });
const revoked = (): unknown[] => callsTo(fetchMock, LOGOUT).map(callBody);

/** Makes the store's next write of `key` wait for the returned gate, then go on or fail. */
function holdNextWrite(key: string): ReturnType<typeof deferred<void>> {
  const gate = deferred<void>();
  let armed = true;
  secureStoreMock.setItemAsync.mockImplementation(async (written: string, value: string) => {
    if (armed && written === key) {
      armed = false;
      await gate.promise;
    }
    await setItem?.(written, value);
  });
  return gate;
}

/** Fails the store's next write of `key`, once. */
function failNextWrite(key: string): void {
  let armed = true;
  secureStoreMock.setItemAsync.mockImplementation(async (written: string, value: string) => {
    if (armed && written === key) {
      armed = false;
      throw new Error("keychain busy");
    }
    await setItem?.(written, value);
  });
}

/** A signed in, on `server`, with its token stored. */
async function signedInAsA(): Promise<Server> {
  const server = serve();
  await signIn(user);
  expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user });
  expect(storedRefreshToken()).toBe("refresh-a1");
  fetchMock.mockClear();
  return server;
}

beforeEach(() => {
  fetchMock = installFetchMock();
  resetSecureStore();
  attachQueryClient(new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } }));
  consoleWatch = watchConsole();
});

afterEach(() => {
  stopTask();
  stopTask = () => undefined;
  if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
  if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
  consoleWatch.assertNoTokenLogged();
  consoleWatch.restore();
});

describe("a session a sign-in replaces on the device is revoked (N1, #799 N4)", () => {
  it("B signs in over A: A's session goes on the server, B's stays", async () => {
    const server = await signedInAsA();

    await signIn(ACCOUNT_B);
    await settle(); // the replaced session's revoke does not hold the sign-in back

    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(storedRefreshToken()).toBe("refresh-b2");
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.liveSessions(user)).toBe(0);
    expect(server.liveSessions(ACCOUNT_B)).toBe(1);
  });

  it("A's logout overtaken by B's committed sign-in: A is still revoked", async () => {
    const server = await signedInAsA();
    const cleanup = deferred<void>();
    stopTask = beforeSignOut(() => cleanup.promise, { timeoutMs: 3_000 });

    const leavingA = logout();
    await signIn(ACCOUNT_B);
    cleanup.resolve();
    await leavingA; // A is no longer current: its logout has nothing left to end
    await settle();

    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(server.liveSessions(user)).toBe(0);
    expect(server.liveSessions(ACCOUNT_B)).toBe(1);
  });
});

describe("an account is not left on screen with nothing behind it (N2)", () => {
  it("B's commit fails after its token write: A, whose token it replaced, is signed out at once", async () => {
    const server = await signedInAsA();
    const forget = jest.fn();
    const stopForgetting = onSignOut(forget);
    failNextWrite(SESSION_GENERATION_KEY);
    try {
      await expect(signIn(ACCOUNT_B)).rejects.toThrow("keychain busy");
      expect(sessionStore.getState()).toMatchObject({
        status: "signedOut",
        user: null,
        accessToken: null,
      });
      expect(forget).toHaveBeenCalledTimes(1);
    } finally {
      stopForgetting();
    }
    await settle();

    expect(storedRefreshToken()).toBeNull();
    expect(server.liveSessions(user)).toBe(0);
    expect(server.liveSessions(ACCOUNT_B)).toBe(0);
  });

  it("A's refresh answers while B's sign-in is being stored, and B's token write fails: A is signed out", async () => {
    const server = await signedInAsA();
    const refreshAnswer = server.hold(REFRESH);
    const refreshing = refreshSession();
    await settle(); // A's refresh is sent: the stored token is rotated out once it answers
    const write = holdNextWrite(REFRESH_TOKEN_KEY);
    const signingB = signIn(ACCOUNT_B);
    await settle(); // B's token write is held
    refreshAnswer.release();
    await settle(); // A's answer is taken; its write waits behind B's
    const logouts = server.hold(LOGOUT);
    write.reject(new Error("keychain busy"));
    await settle(); // A's write is refused while B is applied
    logouts.release();

    await expect(signingB).rejects.toThrow("keychain busy");
    await expect(refreshing).rejects.toMatchObject(SUPERSEDED);
    await settle();

    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    expect(server.liveSessions(user)).toBe(0);
  });

  it("B's token write fails before it replaces anything: A stays signed in, with its token", async () => {
    const server = await signedInAsA();
    failNextWrite(REFRESH_TOKEN_KEY);

    await expect(signIn(ACCOUNT_B)).rejects.toThrow("keychain busy");
    await settle();

    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(storedRefreshToken()).toBe("refresh-a1");
    expect(revoked()).toEqual([{ refresh_token: "refresh-b2" }]);
    expect(server.liveSessions(user)).toBe(1);
  });

  it("A's logout in progress is left to end A: its own cleanup still goes out under A", async () => {
    const server = await signedInAsA();
    const cleanup = deferred<void>();
    // The push token's removal, as the app arms it: pinned when the logout starts.
    stopTask = beforeSignOut(
      () => {
        const pinned = sessionGeneration();
        return cleanup.promise.then(() =>
          apiDelete(
            DEVICES,
            { expo_push_token: "ExponentPushToken[device-1]" },
            { auth: true, generation: pinned, signOutCleanup: true },
          ).then(() => undefined),
        );
      },
      { timeoutMs: 3_000 },
    );
    const leavingA = logout();
    failNextWrite(SESSION_GENERATION_KEY);

    await expect(signIn(ACCOUNT_B)).rejects.toThrow("keychain busy");
    cleanup.resolve();
    await leavingA;
    await settle();

    expect(callHeader(callsTo(fetchMock, DEVICES)[0], "Authorization")).toBe("Bearer access-1");
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    expect(server.liveSessions(user)).toBe(0);
  });
});

describe("a sign-in refused once stored is off the device before it is answered (N3)", () => {
  it("A's logout begins while B's sign-in is being stored: no start after the refusal restores B", async () => {
    const server = await signedInAsA();
    const write = holdNextWrite(REFRESH_TOKEN_KEY);
    const signingB = signIn(ACCOUNT_B);
    await settle(); // B's answer is taken; its token write is held
    // The logout's take of the stored token is slow: the keychain step after B's commit.
    const take = deferred<void>();
    let holdTake = true;
    secureStoreMock.getItemAsync.mockImplementation(async (key: string) => {
      if (holdTake && key === REFRESH_TOKEN_KEY) {
        holdTake = false;
        await take.promise;
      }
      return (await getItem?.(key)) ?? null;
    });
    server.down = true; // offline from here: no revoke reaches the server
    const leavingA = logout(); // no beforeSignOut task: A's sign-out begins at once
    // What the device holds at the moment the refusal is answered.
    const answered = signingB.then(
      () => ({ error: null, kept: snapshotSecureStore() }),
      (error: unknown) => ({ error, kept: snapshotSecureStore() }),
    );
    write.resolve();
    await settle(); // B's write commits, then the refusal
    take.resolve();
    const { error, kept } = await answered;
    await leavingA.catch(() => undefined);

    expect(error).toMatchObject(SUPERSEDED);
    expect(kept.get(REFRESH_TOKEN_KEY)).toBeUndefined();
    // The app killed as the refusal is answered, and started again online.
    restoreSecureStore(kept);
    server.down = false;
    sessionStore.setState({ status: "restoring" });
    fetchMock.mockClear();
    await restoreSession();

    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(callsTo(fetchMock, REFRESH)).toHaveLength(0);
  });

  it("the discard takes only the token it names", async () => {
    seedRefreshToken("refresh-newer");
    await refreshTokenStorage.discard("refresh-refused");
    expect(storedRefreshToken()).toBe("refresh-newer");
    await refreshTokenStorage.discard("refresh-newer");
    expect(storedRefreshToken()).toBeNull();
  });
});
