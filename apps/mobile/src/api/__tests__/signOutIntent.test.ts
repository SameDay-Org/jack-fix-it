import { QueryClient } from "@tanstack/react-query";

import { apiDelete, apiGet } from "../client";
import {
  attachQueryClient,
  beforeSignOut,
  login,
  logout,
  onSignOut,
  restoreSession,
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
  errorResponse,
  installFetchMock,
  jsonResponse,
  ONBOARDING_MARKER_KEY,
  REFRESH_TOKEN_KEY,
  resetSecureStore,
  restoreSecureStore,
  secureStoreMock,
  seedRefreshToken,
  seedSignOutIntent,
  SESSION_GENERATION_KEY,
  settle,
  SIGN_OUT_INTENT_KEY,
  snapshotSecureStore,
  storedRefreshToken,
  storedSessionGeneration,
  storedSignOutIntent,
  user,
  watchConsole,
  type FetchMock,
} from "./helpers";

jest.mock("../config", () => jest.requireActual("./helpers").configMock);
jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock);

// A logout the app is killed in the middle of (#768): the person pressed Log out, the push token's
// removal was still running (bounded at 3 s), and the process died. A new start is simulated by
// the session store back at "restoring" with what the device kept.

const REFRESH = "/v1/auth/refresh";
const LOGOUT = "/v1/auth/logout";
const DEVICES = "/v1/devices";
const ME = "/v1/auth/me";
const SIGNED_OUT = {
  status: "signedOut",
  user: null,
  accessToken: null,
  accessTokenExpiresAt: null,
  cleanupPending: false,
  restoreFailure: null,
  onboardingUserId: null,
};
const SUPERSEDED = { name: "SessionExpiredError", reason: "superseded" };

let fetchMock: FetchMock;
let consoleWatch: ReturnType<typeof watchConsole>;
let stopTask: () => void;
let seen: { status: string; user: string | null }[];
let stopWatching: () => void;

/** The server: refresh rotates to pair 2, login answers pair 5, the rest succeed empty. */
function serve(refresh: () => Response = () => jsonResponse(200, authResponse(2))): void {
  fetchMock.mockImplementation(async (url) => {
    const path = new URL(url).pathname;
    if (path === REFRESH) return refresh();
    if (path === "/v1/auth/login") return jsonResponse(200, authResponse(5));
    if (path === ME) return jsonResponse(200, user);
    return jsonResponse(204);
  });
}

/** The paths the device called, in order. */
const paths = (): string[] => fetchMock.mock.calls.map(callPath);

/** A new start: memory is empty, the device keeps what it stored. */
function newStart(): void {
  sessionStore.setState({ ...SIGNED_OUT, status: "restoring" });
  seen = [];
}

beforeEach(() => {
  fetchMock = installFetchMock();
  resetSecureStore();
  attachQueryClient(new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } }));
  consoleWatch = watchConsole();
  // The push token's removal, as the app arms it at start: pinned, marked as the logout's own.
  stopTask = beforeSignOut(
    () =>
      apiDelete(
        DEVICES,
        { expo_push_token: "ExponentPushToken[device-1]" },
        { auth: true, generation: sessionGeneration(), signOutCleanup: true },
      ).then(() => undefined),
    { timeoutMs: 3_000 },
  );
  newStart();
  stopWatching = sessionStore.subscribe((state) =>
    seen.push({ status: state.status, user: state.user?.id ?? null }),
  );
});

afterEach(() => {
  stopWatching();
  stopTask();
  consoleWatch.assertNoTokenLogged();
  consoleWatch.restore();
});

describe("a logout the app was killed in (#768)", () => {
  it("the next start ends it before anything is shown: push removal, revoke, signed out", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    serve();

    await restoreSession();

    expect(paths()).toEqual([REFRESH, DEVICES, LOGOUT]);
    expect(callHeader(callsTo(fetchMock, DEVICES)[0], "Authorization")).toBe("Bearer access-2");
    expect(callBody(callsTo(fetchMock, LOGOUT)[0])).toEqual({ refresh_token: "refresh-2" });
    expect(storedRefreshToken()).toBeNull();
    expect(storedSignOutIntent()).toBeNull();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    // Never signed in on screen, and no account published on the way.
    expect(seen.map(({ status }) => status)).not.toContain("signedIn");
    expect(seen.every(({ user: id }) => id === null)).toBe(true);
    expect(console.warn).not.toHaveBeenCalled();
  });

  it("offline at that start: nothing reaches the server, and the device still forgets the session", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    fetchMock.mockRejectedValue(new TypeError("Network request failed"));

    await restoreSession();

    // The refresh and the revoke were tried; with no credentials the removal was not.
    expect(paths()).toEqual([REFRESH, LOGOUT]);
    expect(callBody(callsTo(fetchMock, LOGOUT)[0])).toEqual({ refresh_token: "refresh-1" });
    expect(storedRefreshToken()).toBeNull();
    expect(storedSignOutIntent()).toBeNull();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    expect(seen.map(({ status }) => status)).not.toContain("signedIn");
  });

  it("a session the server already ended is forgotten, with the intent", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    serve(() => errorResponse(401, "invalid_refresh_token"));

    await restoreSession();

    expect(paths()).toEqual([REFRESH]);
    expect(storedRefreshToken()).toBeNull();
    expect(storedSignOutIntent()).toBeNull();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    expect(seen.map(({ status }) => status)).not.toContain("signedIn");
  });

  it("a request racing that start sends nothing and never brings the session back", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    serve();

    const [, request] = await Promise.all([
      restoreSession(),
      apiGet(ME, { auth: true }).catch((error: unknown) => error),
    ]);

    expect(request).toMatchObject(SUPERSEDED);
    expect(callsTo(fetchMock, ME)).toHaveLength(0);
    expect(callsTo(fetchMock, REFRESH)).toHaveLength(1);
    expect(storedRefreshToken()).toBeNull();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    expect(seen.map(({ status }) => status)).not.toContain("signedIn");
  });

  it("a background start that never restores (a location fix) cannot refresh that session", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    serve();

    await expect(apiGet(ME, { auth: true })).rejects.toMatchObject(SUPERSEDED);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(sessionStore.getState().status).toBe("restoring");
    // Left for the next start to end.
    expect(storedRefreshToken()).toBe("refresh-1");
    expect(storedSignOutIntent()).toBe("gen-1");
  });

  it("a refresh with the intent unreadable is refused like a pending one", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    serve();
    const getItem = secureStoreMock.getItemAsync.getMockImplementation();
    secureStoreMock.getItemAsync.mockImplementation(async (key: string) => {
      if (key === SIGN_OUT_INTENT_KEY) throw new Error("keychain locked");
      return (await getItem?.(key)) ?? null;
    });
    try {
      await expect(apiGet(ME, { auth: true })).rejects.toMatchObject(SUPERSEDED);
    } finally {
      if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
    }

    expect(fetchMock).not.toHaveBeenCalled();
    expect(sessionStore.getState().status).toBe("restoring");
  });

  it("an intent that cannot be read routes as signed out and deletes nothing", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1");
    const getItem = secureStoreMock.getItemAsync.getMockImplementation();
    secureStoreMock.getItemAsync.mockImplementation(async (key: string) => {
      if (key === SIGN_OUT_INTENT_KEY) throw new Error("keychain locked");
      return (await getItem?.(key)) ?? null;
    });
    try {
      await restoreSession();
    } finally {
      if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
    }

    expect(fetchMock).not.toHaveBeenCalled();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    expect(storedRefreshToken()).toBe("refresh-1");
    expect(storedSignOutIntent()).toBe("gen-1");
  });

  it("a start whose refresh cannot read the intent routes as signed out, never left restoring", async () => {
    // No logout was lost. The start reads that; the refresh's own read then fails (the keychain).
    seedRefreshToken("refresh-1");
    serve();
    const getItem = secureStoreMock.getItemAsync.getMockImplementation();
    let reads = 0;
    secureStoreMock.getItemAsync.mockImplementation(async (key: string) => {
      if (key === SIGN_OUT_INTENT_KEY && ++reads > 1) throw new Error("keychain locked");
      return (await getItem?.(key)) ?? null;
    });
    try {
      await restoreSession();
    } finally {
      if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
    }

    expect(reads).toBe(2);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    // Nothing deleted: the next start restores the session.
    expect(storedRefreshToken()).toBe("refresh-1");
  });
});

describe("the intent of a logout that ends normally (#768)", () => {
  it("is on the device from the press while the removal runs, and gone once the session ends", async () => {
    serve();
    await login({ email: user.email, password: "correct horse battery" });
    const generation = storedSessionGeneration();
    expect(generation).not.toBeNull();
    const removal = deferred<Response>();
    fetchMock.mockImplementationOnce(() => removal.promise); // the push token's DELETE

    const signingOut = logout();
    await settle();
    expect(callsTo(fetchMock, DEVICES)).toHaveLength(1);
    expect(storedSignOutIntent()).toBe(generation);

    removal.resolve(jsonResponse(204));
    await signingOut;

    expect(storedSignOutIntent()).toBeNull();
    expect(storedRefreshToken()).toBeNull();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
  });

  it("tells its tasks whose logout it is: the account at a press, none at a start ending a lost one", async () => {
    const accounts: (string | null)[] = [];
    const stop = beforeSignOut(async (account) => void accounts.push(account?.id ?? null), {
      timeoutMs: 3_000,
    });
    try {
      serve();
      await login({ email: user.email, password: "correct horse battery" });
      await logout();
      expect(accounts).toEqual([user.id]);

      seedRefreshToken("refresh-1");
      seedSignOutIntent("gen-1");
      newStart();
      await restoreSession();
      expect(accounts).toEqual([user.id, null]);
    } finally {
      stop();
    }
  });
});

describe("a sign-in after a lost logout (#768)", () => {
  it("starts clean: the intent goes, the session gets its own generation, and a restart keeps it", async () => {
    seedSignOutIntent("gen-old"); // the logout's token is gone, its intent could not be deleted
    serve();

    await login({ email: user.email, password: "correct horse battery" });
    expect(storedSignOutIntent()).toBeNull();
    expect(storedSessionGeneration()).not.toBe("gen-old");

    newStart();
    await restoreSession();
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(callsTo(fetchMock, LOGOUT)).toHaveLength(0);
  });

  it("a stale intent for another account does not sign out a new login", async () => {
    // B's session is stored under its own generation; the intent names an earlier session's.
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-b", "gen-a");
    serve();

    await restoreSession();

    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(paths()).toEqual([REFRESH]);
    expect(storedSignOutIntent()).toBeNull(); // the stale one went at that start
    expect(storedRefreshToken()).toBe("refresh-2");
  });
});

// B signs in on a device that still holds A's token and the intent of A's lost logout: the start
// could not read the intent, so it showed Welcome and deleted nothing. Whatever the store does to
// B's writes, and wherever the process dies among them, A is never signed in again (#798 review).

const ACCOUNT_B: typeof user = {
  ...user,
  id: "22222222-2222-4222-8222-222222222222",
  email: "second.account@example.com",
  public_code: "B2Q29MXB",
};

type TwoAccountServer = { down: boolean; liveSessions: (account: typeof user) => number };

/**
 * Two accounts on one server. The device's "refresh-1" is A's; a login answers B's "refresh-b". A
 * refresh rotates a live token (the old one stops working), a logout revokes it, and a token that
 * is not live gets 401. While `down`, nothing reaches it: it is a process that died.
 */
function serveTwoAccounts(): TwoAccountServer {
  const owners = new Map<string, typeof user>([["refresh-1", user]]);
  const live = new Set(["refresh-1"]);
  let pairs = 0;
  const issue = (account: typeof user, token: string): Response => {
    owners.set(token, account);
    live.add(token);
    return jsonResponse(200, { ...authResponse(++pairs), user: account, refresh_token: token });
  };
  const server: TwoAccountServer = {
    down: false,
    liveSessions: (account) => [...live].filter((token) => owners.get(token) === account).length,
  };
  fetchMock.mockImplementation(async (url, init) => {
    if (server.down) throw new TypeError("Network request failed");
    const path = new URL(url).pathname;
    const sent = init?.body ? (JSON.parse(String(init.body)) as { refresh_token?: string }) : {};
    const token = sent.refresh_token ?? "";
    if (path === "/v1/auth/login") return issue(ACCOUNT_B, "refresh-b");
    if (path === REFRESH) {
      const account = owners.get(token);
      if (!account || !live.has(token)) return errorResponse(401, "invalid_refresh_token");
      live.delete(token);
      return issue(account, `${token}.${pairs + 1}`);
    }
    if (path === LOGOUT) live.delete(token);
    return jsonResponse(204);
  });
  return server;
}

/** The start after A's lost logout could not read its intent: Welcome, A's token and intent kept. */
async function welcomeOverLostLogout(): Promise<void> {
  seedRefreshToken("refresh-1");
  seedSignOutIntent("gen-a");
  const getItem = secureStoreMock.getItemAsync.getMockImplementation();
  secureStoreMock.getItemAsync.mockImplementation(async (key: string) => {
    if (key === SIGN_OUT_INTENT_KEY) throw new Error("keychain locked");
    return (await getItem?.(key)) ?? null;
  });
  try {
    await restoreSession();
  } finally {
    if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
  }
  expect(sessionStore.getState()).toEqual(SIGNED_OUT);
  expect(storedRefreshToken()).toBe("refresh-1");
  expect(storedSignOutIntent()).toBe("gen-a");
}

type Fault = "fails" | "dies";

/**
 * Breaks the store's `k`th write from now (a set or a delete) and lists every write. "fails": that
 * write throws. "dies": the process dies just before it, so the device keeps what it held then
 * and nothing the dead process sends reaches the server. `end()` puts that device back.
 */
function breakWrite(
  k: number,
  fault: Fault,
  server: TwoAccountServer,
): { writes: string[]; end: () => void } {
  const setItem = secureStoreMock.setItemAsync.getMockImplementation();
  const deleteItem = secureStoreMock.deleteItemAsync.getMockImplementation();
  const writes: string[] = [];
  let kept: ReadonlyMap<string, string> | null = null;
  const strike = (write: string): void => {
    writes.push(write);
    if (writes.length !== k) return;
    if (fault === "dies") {
      kept = snapshotSecureStore();
      server.down = true;
    }
    throw new Error(`store write ${k} ${fault}`);
  };
  secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
    strike(`set ${key}`);
    await setItem?.(key, value);
  });
  secureStoreMock.deleteItemAsync.mockImplementation(async (key: string) => {
    strike(`delete ${key}`);
    await deleteItem?.(key);
  });
  return {
    writes,
    end: () => {
      if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
      if (deleteItem) secureStoreMock.deleteItemAsync.mockImplementation(deleteItem);
      if (kept) restoreSecureStore(kept);
      server.down = false;
    },
  };
}

/** B's login through `broken`; resolves to whether it signed in. */
async function signInB(broken: { end: () => void }): Promise<boolean> {
  try {
    const signedIn = await login({
      email: ACCOUNT_B.email,
      password: "correct horse battery",
    }).then(
      () => true,
      () => false,
    );
    await settle(); // the sign-in's own best-effort writes
    return signedIn;
  } finally {
    broken.end();
  }
}

describe("a sign-in over a lost logout's token (#768, #798 review)", () => {
  it("writes its token, then its generation (the commit), then deletes the old intent", async () => {
    await welcomeOverLostLogout();
    const server = serveTwoAccounts();
    const broken = breakWrite(Number.POSITIVE_INFINITY, "fails", server);

    expect(await signInB(broken)).toBe(true);

    // The four writes the table below breaks one at a time.
    expect(broken.writes).toEqual([
      `set ${REFRESH_TOKEN_KEY}`,
      `set ${SESSION_GENERATION_KEY}`,
      `delete ${SIGN_OUT_INTENT_KEY}`,
      `delete ${ONBOARDING_MARKER_KEY}`,
    ]);
    newStart();
    await restoreSession();
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(callsTo(fetchMock, LOGOUT)).toHaveLength(0);
  });

  it("whose token write fails keeps A's logout pending, and the next start ends it", async () => {
    await welcomeOverLostLogout();
    const server = serveTwoAccounts();
    const setItem = secureStoreMock.setItemAsync.getMockImplementation();
    secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
      if (key === REFRESH_TOKEN_KEY && value === "refresh-b") throw new Error("keychain busy");
      await setItem?.(key, value);
    });
    try {
      await expect(
        login({ email: ACCOUNT_B.email, password: "correct horse battery" }),
      ).rejects.toThrow("keychain busy");
    } finally {
      if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
    }
    expect(callBody(callsTo(fetchMock, LOGOUT)[0])).toEqual({ refresh_token: "refresh-b" });
    expect(storedRefreshToken()).toBe("refresh-1");
    expect(storedSignOutIntent()).toBe("gen-a");

    newStart();
    await restoreSession();

    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    expect(seen.map(({ status }) => status)).not.toContain("signedIn");
    expect(server.liveSessions(user)).toBe(0); // A's logout ended at this start
    expect(storedRefreshToken()).toBeNull();
    expect(storedSignOutIntent()).toBeNull();
  });

  describe.each<Fault>(["fails", "dies"])("whose store write %s", (fault) => {
    it.each([
      [1, "B's token", "signedOut"],
      [2, "B's generation", "signedOut"],
      [3, "the old intent's delete", "signedIn"],
      [4, "the onboarding marker's delete", "signedIn"],
    ])(
      "at write %i (%s): A is never signed in again, and B is only once committed (%s)",
      async (k, _write, next) => {
        await welcomeOverLostLogout();
        const server = serveTwoAccounts();
        const broken = breakWrite(k, fault, server);

        const signedIn = await signInB(broken);

        expect(broken.writes.length).toBeGreaterThanOrEqual(k);
        // A sign-in that failed keeps nothing of B on the device.
        if (fault === "fails" && !signedIn) expect(storedRefreshToken()).not.toBe("refresh-b");
        const heldA = storedRefreshToken() === "refresh-1";

        newStart();
        await restoreSession();

        const state = sessionStore.getState();
        if (next === "signedIn")
          expect(state).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
        else expect(state).toEqual(SIGNED_OUT);
        if (fault === "fails") expect(signedIn).toBe(next === "signedIn");
        // Never A: not on screen at this start, and none of its tokens left on the device.
        expect(seen.some(({ user: id }) => id === user.id)).toBe(false);
        expect(storedRefreshToken() ?? "").not.toMatch(/^refresh-1/);
        // A's token still on the device at this start: its logout ended, revoked on the server.
        if (heldA) expect(server.liveSessions(user)).toBe(0);
        expect(storedSignOutIntent()).toBeNull();
      },
    );
  });
});

// With the sign-in barrier (#773) merged: a sign-in's server session is revoked once whatever
// fails, only a sign-in's store failure revokes, and the screen rule uses the applied session.
describe("a sign-in with the sign-in barrier (#768, #773)", () => {
  /** A signed in from its stored token, on the two-account server. */
  async function signedInAsA(): Promise<TwoAccountServer> {
    seedRefreshToken("refresh-1");
    const server = serveTwoAccounts();
    await restoreSession();
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    return server;
  }

  const revoked = (): unknown[] => callsTo(fetchMock, LOGOUT).map(callBody);

  it("abandoned because A's data cannot be forgotten: B's session is revoked once", async () => {
    await signedInAsA();
    const stop = onSignOut(() => {
      throw new Error("cleanup failure");
    });
    try {
      await expect(
        login({ email: ACCOUNT_B.email, password: "correct horse battery" }),
      ).rejects.toThrow("cleanup failure");
    } finally {
      stop();
    }

    expect(revoked()).toEqual([{ refresh_token: "refresh-b" }]);
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
    expect(storedRefreshToken()).toBeNull();
    expect(storedSignOutIntent()).toBeNull();
  });

  it("whose token write fails: B's session is revoked once", async () => {
    await welcomeOverLostLogout();
    serveTwoAccounts();
    const setItem = secureStoreMock.setItemAsync.getMockImplementation();
    secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
      if (key === REFRESH_TOKEN_KEY && value === "refresh-b") throw new Error("keychain busy");
      await setItem?.(key, value);
    });
    try {
      await expect(
        login({ email: ACCOUNT_B.email, password: "correct horse battery" }),
      ).rejects.toThrow("keychain busy");
    } finally {
      if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
    }

    expect(revoked()).toEqual([{ refresh_token: "refresh-b" }]);
  });

  it("only a sign-in's store failure revokes: a refresh whose new token cannot be stored does not", async () => {
    seedRefreshToken("refresh-1");
    serveTwoAccounts();
    const setItem = secureStoreMock.setItemAsync.getMockImplementation();
    secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
      if (key === REFRESH_TOKEN_KEY) throw new Error("keychain busy");
      await setItem?.(key, value);
    });
    try {
      await restoreSession();
    } finally {
      if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
    }

    expect(paths()).toEqual([REFRESH]);
    expect(sessionStore.getState().status).toBe("signedOut");
    expect(storedRefreshToken()).toBe("refresh-1");
  });

  it("a sign-in while a start ends a lost logout is shown, and that logout's session is revoked", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-a");
    const server = serveTwoAccounts();
    const served = fetchMock.getMockImplementation();
    const refresh = deferred<void>();
    fetchMock.mockImplementation(async (url, init) => {
      if (new URL(url).pathname === REFRESH) await refresh.promise;
      return served ? served(url, init) : jsonResponse(204);
    });

    const start = restoreSession();
    await settle();
    expect(callsTo(fetchMock, REFRESH)).toHaveLength(1); // the finish's refresh, held
    await login({ email: ACCOUNT_B.email, password: "correct horse battery" });
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    refresh.resolve();
    await start;

    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(seen.some(({ user: id }) => id === user.id)).toBe(false);
    expect(server.liveSessions(user)).toBe(0); // the refresh landed after B and was revoked
    expect(storedRefreshToken()).toBe("refresh-b");
    expect(storedSignOutIntent()).toBeNull();
  });
});
