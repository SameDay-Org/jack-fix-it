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
  ONBOARDING_MARKER_KEY,
  REFRESH_TOKEN_KEY,
  REVOCATIONS_KEY,
  resetSecureStore,
  restoreSecureStore,
  secureStoreMock,
  seedRefreshToken,
  SESSION_GENERATION_KEY,
  settle,
  snapshotSecureStore,
  storedRefreshToken,
  storedRevocations,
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
  /** What each device call was answered: 401 for the bearer of a revoked session (#161). */
  deviceAnswers: number[];
};

let fetchMock: FetchMock;
let consoleWatch: ReturnType<typeof watchConsole>;
let stopTask: () => void = () => undefined;
const setItem = secureStoreMock.setItemAsync.getMockImplementation();
const getItem = secureStoreMock.getItemAsync.getMockImplementation();
const deleteItem = secureStoreMock.deleteItemAsync.getMockImplementation();

/**
 * Two accounts. Each login issues a new token of its account ("refresh-a1", "refresh-b2") and
 * starts a session family; a refresh rotates a live token within it (the old one stops working), a
 * logout revokes the whole family, and a token that is not live gets 401. So does a device call
 * whose bearer belongs to a revoked family, as the API answers (#161).
 */
function serve(): Server {
  const owners = new Map<string, typeof user>();
  const live = new Set<string>();
  const held = new Map<string, Promise<void>>();
  // Every token, refresh or access, to the family it belongs to; the families a logout ended.
  const families = new Map<string, string>();
  const ended = new Set<string>();
  let pairs = 0;
  const issue = (account: typeof user, token: string, family = token): Response => {
    owners.set(token, account);
    live.add(token);
    families.set(token, family);
    families.set(`access-${pairs}`, family);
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
    deviceAnswers: [],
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
      return issue(account, `${token}.${pairs}`, families.get(token));
    }
    if (path === LOGOUT) {
      const family = families.get(token) ?? token;
      ended.add(family);
      for (const each of [...live]) if (families.get(each) === family) live.delete(each);
    }
    if (path === DEVICES) {
      const bearer = (new Headers(init?.headers).get("Authorization") ?? "").replace("Bearer ", "");
      const revoked = ended.has(families.get(bearer) ?? "");
      server.deviceAnswers.push(revoked ? 401 : 204);
      if (revoked) return errorResponse(401, "invalid_token");
    }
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

/** Fails the store's next read of `key`, once. */
function failNextRead(key: string): void {
  let armed = true;
  secureStoreMock.getItemAsync.mockImplementation(async (read: string) => {
    if (armed && read === key) {
      armed = false;
      throw new Error("keychain busy");
    }
    return (await getItem?.(read)) ?? null;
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
  if (deleteItem) secureStoreMock.deleteItemAsync.mockImplementation(deleteItem);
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

  it("A's revoke does not hold B's sign-in back: B is signed in while it is unanswered", async () => {
    const server = await signedInAsA();
    const logouts = server.hold(LOGOUT);

    let signedIn = false;
    void signIn(ACCOUNT_B).then(() => {
      signedIn = true;
    });
    await settle();

    expect(signedIn).toBe(true);
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.liveSessions(user)).toBe(1); // A's revoke is still unanswered
    logouts.release();
    await settle();
    expect(server.liveSessions(user)).toBe(0);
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
    // A's session went by the token its refresh was answered. The one it spent is off the list
    // again: no start revokes A again (#880).
    expect(revoked()).toEqual([{ refresh_token: "refresh-b2" }, { refresh_token: "refresh-a1.3" }]);
    expect(storedRevocations()).toEqual([]);
  });

  it("nobody on screen (a start kept A's token: its refresh got 429), and A's refresh answers after B's failed sign-in: A is never shown", async () => {
    const server = await signedInAsA();
    // The app started again with A's token stored, and the start's refresh was rate limited.
    sessionStore.setState({ status: "restoring" });
    fetchMock.mockImplementationOnce(async () => errorResponse(429, "rate_limited"));
    await restoreSession();
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBe("refresh-a1");
    // A background request refreshes A: the server rotates it, and its answer comes back late.
    const serveNow = fetchMock.getMockImplementation();
    let answerRefresh: () => void = () => undefined;
    fetchMock.mockImplementation(async (url, init) => {
      if (!serveNow) throw new Error("no server");
      const answered = await serveNow(url, init);
      if (new URL(url).pathname === REFRESH) {
        await new Promise<void>((resolve) => {
          answerRefresh = resolve;
        });
      }
      return answered;
    });
    const shown: string[] = [];
    const stopWatching = sessionStore.subscribe(({ status, user: account }) => {
      shown.push(account ? `${status} ${account.email}` : status);
    });
    const background = refreshSession();
    await settle();
    failNextWrite(SESSION_GENERATION_KEY); // B's commit fails after its token write replaced A's
    await expect(signIn(ACCOUNT_B)).rejects.toThrow("keychain busy");
    answerRefresh();
    await expect(background).rejects.toMatchObject(SUPERSEDED);
    await settle();
    stopWatching();

    expect(shown.filter((state) => state.startsWith("signedIn"))).toEqual([]);
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    expect(server.liveSessions(user)).toBe(0);
    expect(server.liveSessions(ACCOUNT_B)).toBe(0);
  });

  it("A's token cannot be read as B's write replaces it, and B's commit fails: A is signed out at once (fail closed)", async () => {
    const server = await signedInAsA();
    failNextRead(REFRESH_TOKEN_KEY);
    failNextWrite(SESSION_GENERATION_KEY);

    await expect(signIn(ACCOUNT_B)).rejects.toThrow("keychain busy");

    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    await settle();
    // A's token was never read: its session is left to the server's expiry.
    expect(revoked()).toEqual([{ refresh_token: "refresh-b2" }]);
    expect(server.liveSessions(user)).toBe(1);
  });

  it("A's token cannot be read as B's write replaces it: B is signed in", async () => {
    await signedInAsA();
    failNextRead(REFRESH_TOKEN_KEY);

    await signIn(ACCOUNT_B);

    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(storedRefreshToken()).toBe("refresh-b2");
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

  it("A's logout in progress is left to end A: its own cleanup goes out under A, then A is revoked", async () => {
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
    // Sent while A's session is live: its revoke waits for the logout's tasks (#161: a revoked
    // session's bearer is refused).
    expect(server.deviceAnswers).toEqual([204]);
    // B's, as its commit failed; A's once the logout's tasks have run.
    expect(revoked()).toEqual([{ refresh_token: "refresh-b2" }, { refresh_token: "refresh-a1" }]);
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    expect(server.liveSessions(user)).toBe(0);
  });
});

describe("a refused refresh leaves one token to revoke: the one it was answered (#880)", () => {
  /**
   * A signed in, its refresh sent. `answered()` lets the server's answer arrive: it rotated A's
   * token to "refresh-a1.<n>". No revoke is answered until `revokes.release()`.
   */
  async function refreshingA() {
    const server = await signedInAsA();
    const answer = server.hold(REFRESH);
    const refreshing = refreshSession();
    refreshing.catch(() => undefined);
    await settle();
    const revokes = server.hold(LOGOUT);
    return {
      revokes,
      answered: async (): Promise<void> => {
        answer.release();
        await settle();
      },
      refused: async (): Promise<void> => expect(refreshing).rejects.toMatchObject(SUPERSEDED),
    };
  }

  /** The app opened again on what the device kept: a new process, which knows of no revoke's answer. */
  async function nextStart(kept: ReturnType<typeof snapshotSecureStore>) {
    jest.resetModules();
    const device = jest.requireActual<typeof import("./helpers")>("./helpers");
    device.restoreSecureStore(kept);
    const session = jest.requireActual<typeof import("../session")>("../session");
    fetchMock.mockClear();
    await session.restoreSession();
    await settle();
    return { device, sessionStore: session.sessionStore };
  }

  it("B replaced A while A's logout runs its tasks: when they are done, A's old token does not go back on the list, and the next start sends the new one once", async () => {
    const { answered, refused, revokes } = await refreshingA();
    const cleanup = deferred<void>();
    stopTask = beforeSignOut(() => cleanup.promise, { timeoutMs: 3_000 });
    const leavingA = logout();
    await signIn(ACCOUNT_B);
    expect(storedRevocations()).toEqual(["refresh-a1"]);
    await answered();
    expect(storedRevocations()).toEqual(["refresh-a1.3"]);

    cleanup.resolve();
    await leavingA;
    await settle();

    expect(storedRevocations()).toEqual(["refresh-a1.3"]);
    const kept = snapshotSecureStore(); // the app ends here, no revoke answered
    revokes.release();
    await refused();
    await settle();
    const next = await nextStart(kept);
    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1.3" }]);
  });

  // A's old token is still the stored one then. The API honours a rotated token for a while (a lost
  // answer, #152), so from the moment A is let go of, it is on the list or off the device.
  it.each([
    ["with A's old token on the list", 2, "refresh-a1"],
    ["with it off the device", 3, "refresh-a1"],
    ["with the new one in its place", 4, "refresh-a1.3"],
  ])(
    "B's sign-in could not store its token, and the app is killed %s: the next start does not sign in from it, and revokes A once",
    async (_when, kill, left) => {
      const { answered, refused, revokes } = await refreshingA();
      const write = holdNextWrite(REFRESH_TOKEN_KEY);
      const signingB = signIn(ACCOUNT_B);
      await settle(); // B's token write is held
      await answered(); // A's answer waits behind it
      const kept: ReturnType<typeof snapshotSecureStore>[] = [];
      secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
        await setItem?.(key, value);
        kept.push(snapshotSecureStore());
      });
      secureStoreMock.deleteItemAsync.mockImplementation(async (key: string) => {
        await deleteItem?.(key);
        kept.push(snapshotSecureStore());
      });
      write.reject(new Error("keychain busy"));
      await settle();
      expect(kept.map((now) => [now.get(REFRESH_TOKEN_KEY), now.get(REVOCATIONS_KEY)])).toEqual([
        ["refresh-a1", undefined], // B's write failed: the device is A's again
        ["refresh-a1", '["refresh-b2"]'],
        ["refresh-a1", '["refresh-b2","refresh-a1"]'],
        [undefined, '["refresh-b2","refresh-a1"]'],
        [undefined, '["refresh-b2","refresh-a1.3"]'],
      ]);
      const atKill = kept[kill]; // no revoke answered yet
      revokes.release();
      await expect(signingB).rejects.toThrow("keychain busy");
      await refused();
      await settle();

      const next = await nextStart(atKill);

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
      expect(next.device.storedRefreshToken()).toBeNull();
      expect(revoked()).toEqual([{ refresh_token: "refresh-b2" }, { refresh_token: left }]);
      expect(next.device.storedRevocations()).toEqual([]);
    },
  );

  it("A's logout could not read A's token, and the list fails once as the answer lands: the new token is on it before its revoke is answered", async () => {
    const { answered, refused, revokes } = await refreshingA();
    failNextRead(REFRESH_TOKEN_KEY);
    const leavingA = logout();
    await settle();
    expect(storedRefreshToken()).toBeNull(); // only the token of the answer can end A now
    failNextRead(REVOCATIONS_KEY);
    await answered();
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
    expect(storedRevocations()).toEqual(["refresh-a1.2"]);
    revokes.release();
    await refused();
    await leavingA;
  });

  it("its revoke does not wait for the store", async () => {
    const { answered, refused, revokes } = await refreshingA();
    await signIn(ACCOUNT_B);
    await settle();
    const write = holdNextWrite(REVOCATIONS_KEY);
    await answered();
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }, { refresh_token: "refresh-a1.3" }]);
    expect(storedRevocations()).toEqual(["refresh-a1"]);
    write.resolve();
    revokes.release();
    await refused();
  });

  it("A's logout took A's token before the answer: its revoke does not put that token back on the list", async () => {
    const { answered, refused, revokes } = await refreshingA();
    // The logout's step after the take is slow: the answer lands before the logout's own revoke.
    const marker = deferred<void>();
    secureStoreMock.deleteItemAsync.mockImplementation(async (key: string) => {
      if (key === ONBOARDING_MARKER_KEY) await marker.promise;
      await deleteItem?.(key);
    });
    const leavingA = logout();
    await settle();
    expect(storedRevocations()).toEqual(["refresh-a1"]);
    await answered();
    marker.resolve();
    await settle();

    expect(storedRevocations()).toEqual(["refresh-a1.2"]);
    revokes.release();
    await refused();
    await leavingA;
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

  it("the store cannot read the token as the refused sign-in discards it: still refused as superseded, and B is revoked", async () => {
    const server = await signedInAsA();
    const write = holdNextWrite(REFRESH_TOKEN_KEY);
    const signingB = signIn(ACCOUNT_B);
    await settle(); // B's answer is taken; its token write is held
    const leavingA = logout(); // no beforeSignOut task: A's sign-out begins at once
    // From here the store cannot read the token: the logout's take and the discard both fail to.
    secureStoreMock.getItemAsync.mockImplementation(async (key: string) => {
      if (key === REFRESH_TOKEN_KEY) throw new Error("keychain busy");
      return (await getItem?.(key)) ?? null;
    });
    write.resolve();

    await expect(signingB).rejects.toMatchObject(SUPERSEDED);
    await leavingA.catch(() => undefined);
    await settle();

    expect(revoked()).toContainEqual({ refresh_token: "refresh-b2" });
    expect(server.liveSessions(ACCOUNT_B)).toBe(0);
  });

  it("the discard takes only the token it names", async () => {
    seedRefreshToken("refresh-newer");
    await refreshTokenStorage.discard("refresh-refused");
    expect(storedRefreshToken()).toBe("refresh-newer");
    await refreshTokenStorage.discard("refresh-newer");
    expect(storedRefreshToken()).toBeNull();
  });
});
