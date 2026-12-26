import { QueryClient } from "@tanstack/react-query";

import {
  attachQueryClient,
  login,
  logout,
  onSignOut,
  refreshSession,
  sessionStore,
} from "../session";
import { refreshTokenStorage, revocationStorage, signOutIntentStorage } from "../tokenStorage";
import {
  authResponse,
  callBody,
  callHeader,
  callPath,
  callsTo,
  configMock,
  deferred,
  errorResponse,
  heldBody,
  installFetchMock,
  jsonResponse,
  neverAnswers,
  ONBOARDING_MARKER_KEY,
  REFRESH_TOKEN_KEY,
  REVOCATIONS_KEY,
  resetSecureStore,
  secureStoreMock,
  seedRefreshToken,
  SESSION_GENERATION_KEY,
  settle,
  SIGN_OUT_INTENT_KEY,
  snapshotSecureStore,
  storedRefreshToken,
  storedRevocations,
  user,
  watchConsole,
  type FetchMock,
} from "./helpers";

jest.mock("../config", () => jest.requireActual("./helpers").configMock);
jest.mock("expo-secure-store", () => jest.requireActual("./helpers").secureStoreMock);

// #804 (B), revoke durability, from the Vault's reviews of #799 (N2) and #798 (round 2, N1 and
// N2): a sign-out ends the session even when a forgetter throws; a session the device lets go of
// is revoked on the server even when the app dies before its revoke is answered; and this
// process's own sign-in is not refused because the store cannot read an older logout's intent.

const LOGIN = "/v1/auth/login";
const REFRESH = "/v1/auth/refresh";
const LOGOUT = "/v1/auth/logout";
const ACCOUNT_B: typeof user = {
  ...user,
  id: "22222222-2222-4222-8222-222222222222",
  email: "second.account@example.com",
  public_code: "B2Q29MXB",
};

type Server = {
  /** Nothing reaches the server. */
  down: boolean;
  /** Logouts leave and never come back, as when the app dies with one in flight. */
  dropLogouts: boolean;
  /** The status logouts get instead of 204, as long as it is set. */
  logoutStatus: number | null;
  /** How many more logouts it takes before it answers 429 (the API's rate limit). */
  logoutsLeft: number;
  /** How many of the next logouts it answers 429, before it takes them again. */
  logoutsRefused: number;
  live: (account: typeof user) => number;
};

let fetchMock: FetchMock;
// The store helpers of the newest process a test started, whose store the next start finds.
let latest: typeof import("./helpers") | null = null;
let consoleWatch: ReturnType<typeof watchConsole>;
// The Authorization header of every logout a test's processes sent (null: none).
let logoutBearers: (string | null)[] = [];
const getItem = secureStoreMock.getItemAsync.getMockImplementation();
const setItem = secureStoreMock.setItemAsync.getMockImplementation();
const deleteItem = secureStoreMock.deleteItemAsync.getMockImplementation();

/** The session a fixture token belongs to: a refresh of "refresh-a1" issues "refresh-a1.2". */
const familyOf = (token: string): string => token.split(".")[0];

/**
 * Two accounts. A login issues a new token of its account ("refresh-a1", "refresh-b2"); a refresh
 * rotates a live token; a logout ends the session of the token it names, a rotated one's too, as
 * the API does; a token that is not live gets 401.
 */
function serve(): Server {
  const owners = new Map<string, typeof user>();
  const live = new Set<string>();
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
    dropLogouts: false,
    logoutStatus: null,
    logoutsLeft: Infinity,
    logoutsRefused: 0,
    live: (account) => [...live].filter((token) => owners.get(token) === account).length,
  };
  fetchMock.mockImplementation(async (url, init) => {
    const path = new URL(url).pathname;
    if (path === LOGOUT) logoutBearers.push(new Headers(init?.headers).get("Authorization"));
    if (server.down) throw new TypeError("Network request failed");
    const sent = init?.body ? (JSON.parse(String(init.body)) as Record<string, string>) : {};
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
    if (path === LOGOUT) {
      if (server.dropLogouts) return new Promise<Response>(() => undefined);
      if (server.logoutStatus !== null) return errorResponse(server.logoutStatus, "unavailable");
      if (server.logoutsLeft <= 0) return errorResponse(429, "rate_limited");
      if (server.logoutsRefused > 0) {
        server.logoutsRefused -= 1;
        return errorResponse(429, "rate_limited");
      }
      server.logoutsLeft -= 1;
      for (const each of [...live]) if (familyOf(each) === familyOf(token)) live.delete(each);
    }
    return jsonResponse(204);
  });
  return server;
}

const signIn = (account: typeof user) =>
  login({ email: account.email, password: "fixture-password" });

/** The same sign-in in a process a test started. */
const signInOn = (session: ReturnType<typeof freshProcess>, account: typeof user) =>
  session.login({ email: account.email, password: "fixture-password" });

/** A signed in on `server`, its token stored. */
async function signedInAsA(server: Server = serve()): Promise<Server> {
  await signIn(user);
  expect(storedRefreshToken()).toBe("refresh-a1");
  fetchMock.mockClear();
  return server;
}

/**
 * The app killed now (or when `kept` was taken) and opened again: every module loaded again
 * (nothing in memory) on what the device kept, talking to the same server. Returns the new
 * process's session.
 */
function freshProcess(
  kept = latest ? latest.snapshotSecureStore() : snapshotSecureStore(),
): typeof import("../session") {
  jest.resetModules();
  latest = jest.requireActual<typeof import("./helpers")>("./helpers");
  latest.restoreSecureStore(kept);
  const session = jest.requireActual<typeof import("../session")>("../session");
  session.attachQueryClient(new QueryClient());
  Object.defineProperty(globalThis, "fetch", {
    value: fetchMock,
    writable: true,
    configurable: true,
  });
  fetchMock.mockClear();
  return session;
}

/** The device's store as the newest process sees it (only after `freshProcess`). */
function device(): typeof import("./helpers") {
  if (!latest) throw new Error("no process started since the test began");
  return latest;
}

/** The refresh tokens sent to the server's logout, in order. */
const revoked = (): unknown[] => callsTo(fetchMock, LOGOUT).map(callBody);

/** The bodies of the logouts that revoke `tokens`. */
const bodies = (tokens: string[]): unknown[] => tokens.map((token) => ({ refresh_token: token }));

/** The server's answer to `path` with `token` in its body comes back once the returned function is called. */
function holdAnswer(path: string, token: string): () => void {
  const answer = deferred<void>();
  const serveNow = fetchMock.getMockImplementation();
  fetchMock.mockImplementation(async (url, init) => {
    if (!serveNow) throw new Error("no server");
    const answered = await serveNow(url, init);
    const held = new URL(url).pathname === path && String(init?.body).includes(`"${token}"`);
    if (held) await answer.promise;
    return answered;
  });
  return () => answer.resolve();
}

/** Where the device sets a revoke list aside that it cannot parse. */
const UNPARSED_KEY = "jackfixit.session.pendingRevocations.unparsed";

const bytes = (key: string): string | null => device().snapshotSecureStore().get(key) ?? null;

/**
 * In the newest process, reads of `key` fail: the next `times` of them (all when omitted), once
 * `after` have worked, until the returned function is called.
 */
function failReads(key: string, times = Infinity, after = 0): () => void {
  const store = device().secureStoreMock;
  const read = store.getItemAsync.getMockImplementation();
  let seen = 0;
  let failing = true;
  store.getItemAsync.mockImplementation(async (name: string) => {
    if (name === key) seen += 1;
    if (failing && name === key && seen > after && seen <= after + times) {
      throw new Error("keychain locked");
    }
    return (await read?.(name)) ?? null;
  });
  return () => {
    failing = false;
  };
}

/**
 * In the newest process, the next `times` writes of `key` fail, a set or a delete (all when
 * omitted), until the returned function is called.
 */
function failWrites(key: string, times = Infinity): () => void {
  const store = device().secureStoreMock;
  const set = store.setItemAsync.getMockImplementation();
  const remove = store.deleteItemAsync.getMockImplementation();
  let left = times;
  const strike = (name: string): void => {
    if (name !== key || left <= 0) return;
    left -= 1;
    throw new Error("keychain busy");
  };
  store.setItemAsync.mockImplementation(async (name: string, value: string) => {
    strike(name);
    await set?.(name, value);
  });
  store.deleteItemAsync.mockImplementation(async (name: string) => {
    strike(name);
    await remove?.(name);
  });
  return () => {
    left = 0;
  };
}

/**
 * In the newest process, `act` runs once, as the next write of `key` (a set or a delete) begins:
 * what it changes of the store holds from the step after. When it throws, that write fails.
 */
function atNextWrite(key: string, act: () => void): void {
  const store = device().secureStoreMock;
  const set = store.setItemAsync.getMockImplementation();
  const remove = store.deleteItemAsync.getMockImplementation();
  const strike = (name: string): void => {
    if (name !== key) return;
    if (set) store.setItemAsync.mockImplementation(set);
    if (remove) store.deleteItemAsync.mockImplementation(remove);
    act();
  };
  store.setItemAsync.mockImplementation(async (name: string, value: string) => {
    strike(name);
    await set?.(name, value);
  });
  store.deleteItemAsync.mockImplementation(async (name: string) => {
    strike(name);
    await remove?.(name);
  });
}

/** The store cannot read `keys` until the returned function is called. */
function unreadable(...keys: string[]): () => void {
  secureStoreMock.getItemAsync.mockImplementation(async (read: string) => {
    if (keys.includes(read)) throw new Error("keychain locked");
    return (await getItem?.(read)) ?? null;
  });
  return () => {
    if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
  };
}

/** Collects what the device holds each time the newest process changes its store, from now on. */
function watchStore(): ReturnType<typeof snapshotSecureStore>[] {
  const { secureStoreMock: store, snapshotSecureStore: snapshot } = latest ?? {
    secureStoreMock,
    snapshotSecureStore,
  };
  const set = store.setItemAsync.getMockImplementation();
  const remove = store.deleteItemAsync.getMockImplementation();
  const kept: ReturnType<typeof snapshotSecureStore>[] = [];
  store.setItemAsync.mockImplementation(async (name: string, value: string) => {
    await set?.(name, value);
    kept.push(snapshot());
  });
  store.deleteItemAsync.mockImplementation(async (name: string) => {
    await remove?.(name);
    kept.push(snapshot());
  });
  return kept;
}

beforeEach(() => {
  latest = null;
  logoutBearers = [];
  fetchMock = installFetchMock();
  resetSecureStore();
  attachQueryClient(new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } }));
  consoleWatch = watchConsole();
});

afterEach(() => {
  jest.useRealTimers();
  if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
  if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
  if (deleteItem) secureStoreMock.deleteItemAsync.mockImplementation(deleteItem);
  consoleWatch.assertNoTokenLogged();
  consoleWatch.restore();
  // A revoke names its session in the body alone, whoever is on screen (#880).
  expect(logoutBearers.filter((bearer) => bearer !== null)).toEqual([]);
});

describe("a sign-out whose forgetter throws still ends the session (#799 N2)", () => {
  it("a logout: the token comes off the device and is revoked, then the failure is thrown, and B can sign in", async () => {
    const server = await signedInAsA();
    const stopForgetting = onSignOut(() => {
      throw new Error("account-data cleanup failure");
    });
    try {
      await expect(logout()).rejects.toThrow("account-data cleanup failure");
    } finally {
      stopForgetting();
    }

    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);
    // The sign-out's barrier is down: the next sign-in is not refused.
    await signIn(ACCOUNT_B);
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
  });

  it("a session the server ended (401): its token still comes off the device", async () => {
    await signedInAsA();
    await refreshSession(); // rotates A to "refresh-a1.2"
    seedRefreshToken("refresh-a1"); // a token the server no longer takes
    const stopForgetting = onSignOut(() => {
      throw new Error("account-data cleanup failure");
    });
    try {
      await expect(refreshSession()).rejects.toThrow("account-data cleanup failure");
    } finally {
      stopForgetting();
    }

    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(storedRefreshToken()).toBeNull();
    await signIn(ACCOUNT_B);
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
  });
});

describe("a session the device lets go of is revoked, across a kill (#798 r2 N2)", () => {
  it("killed with the logout's revoke in flight: the next start sends it, and the one after sends nothing", async () => {
    const server = await signedInAsA();
    server.dropLogouts = true;
    void logout();
    await settle(); // the token is off the device; its revoke never comes back
    expect(storedRefreshToken()).toBeNull();
    expect(storedRevocations()).toEqual(["refresh-a1"]);
    server.dropLogouts = false;

    const first = freshProcess();
    await first.restoreSession();
    await settle(); // the list goes out after the start, without holding it back

    expect(first.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);
    expect(device().storedRevocations()).toEqual([]);

    const second = freshProcess();
    await second.restoreSession();
    await settle();
    expect(revoked()).toEqual([]);
  });

  it("offline at the logout: the revoke fails, and the next start online sends it", async () => {
    const server = await signedInAsA();
    server.down = true;
    await logout();
    await settle(); // the failed revoke's answer is handled: no answer keeps the token listed
    expect(storedRevocations()).toEqual(["refresh-a1"]);
    server.down = false;

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);
    expect(device().storedRevocations()).toEqual([]);
  });

  it("B signs in over A, killed before A's revoke is answered: the next start restores B and revokes A", async () => {
    const server = await signedInAsA();
    server.dropLogouts = true;
    await signIn(ACCOUNT_B);
    await settle();
    expect(storedRevocations()).toEqual(["refresh-a1"]);
    server.dropLogouts = false;

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);
    expect(server.live(ACCOUNT_B)).toBe(1);
  });

  it("B's token write fails before it replaces anything: A stays, off the revoke list, and a start restores it", async () => {
    const server = await signedInAsA();
    const setItem = secureStoreMock.setItemAsync.getMockImplementation();
    secureStoreMock.setItemAsync.mockImplementation(async (key: string, value: string) => {
      if (key === REFRESH_TOKEN_KEY && value.startsWith("refresh-b"))
        throw new Error("keychain busy");
      await setItem?.(key, value);
    });
    try {
      await expect(signIn(ACCOUNT_B)).rejects.toThrow("keychain busy");
    } finally {
      if (setItem) secureStoreMock.setItemAsync.mockImplementation(setItem);
    }
    await settle();
    expect(storedRefreshToken()).toBe("refresh-a1");
    expect(storedRevocations()).toEqual([]); // B's, revoked and answered

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(server.live(user)).toBe(1);
  });

  it("killed between the token's place on the list and its delete: the start never signs in from it, and ends it", async () => {
    const server = await signedInAsA();
    // What a sign-out's take leaves when the app dies inside it: the token, already on the list.
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-a1"]));

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(callsTo(fetchMock, REFRESH)).toHaveLength(0);
    expect(device().storedRefreshToken()).toBeNull();
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);
  });

  it.each([
    ["with every call of the store answered", () => undefined],
    // The start's own read of the list works, the one its refresh makes does not (#880).
    ["with the list unreadable as its refresh leaves", () => failReads(REVOCATIONS_KEY, 1, 1)],
    // The refresh is stored and the old token is off the list: only the new one can end A (#880).
    [
      "with the token unreadable from the list's next write on",
      () => atNextWrite(REVOCATIONS_KEY, () => void failReads(REFRESH_TOKEN_KEY)),
    ],
  ])(
    "killed inside the logout's take, its intent recorded: the start, %s, ends the logout and revokes that session once",
    async (_with, fail) => {
      const server = await signedInAsA();
      // The logout recorded its intent and put the token on the list; the app died before the delete.
      await signOutIntentStorage.record();
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-a1"]));

      const next = freshProcess();
      fail();
      await next.restoreSession();
      await settle();

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(device().storedRefreshToken()).toBeNull();
      // The start's refresh rotated A's token for the logout's tasks: the rotated one is revoked,
      // which ends A's session, and the one it replaced is not sent again.
      expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
      expect(server.live(user)).toBe(0);
      expect(device().storedRevocations()).toEqual([]);
    },
  );

  // The API answers 204, 422 or 429: a 401, 403 or 404 comes from something in front of it, with
  // the session still live (#880).
  it.each([401, 403, 404, 429, 500, 503])(
    "a revoke answered %i stays on the list, and the next start sends it again",
    async (status) => {
      const server = await signedInAsA();
      server.logoutStatus = status;
      await logout();
      await settle();
      expect(storedRevocations()).toEqual(["refresh-a1"]);
      server.logoutStatus = null;

      const next = freshProcess();
      await next.restoreSession();
      await settle();

      expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
      expect(server.live(user)).toBe(0);
      expect(device().storedRevocations()).toEqual([]);
    },
  );

  it.each([400, 422])(
    "a revoke answered %i is refused for good: off the list, and no start sends it again (#880)",
    async (status) => {
      const server = await signedInAsA();
      server.logoutStatus = status;
      await logout();
      await settle();
      expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
      expect(storedRevocations()).toEqual([]);
      server.logoutStatus = null;

      await freshProcess().restoreSession();
      await settle();

      expect(revoked()).toEqual([]);
    },
  );

  it.each([
    ["no revoke", 0],
    ["one revoke", 1],
  ])(
    "the server takes %s, then answers 429: the start stops there, and the next one sends the rest (#880)",
    async (_taken, taken) => {
      const server = await signedInAsA();
      const list = ["refresh-x1", "refresh-x2", "refresh-x3"];
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
      server.logoutsLeft = taken;

      const first = freshProcess();
      await first.restoreSession();
      await settle();

      // The one refused is the last one sent: the next would be refused too.
      expect(revoked()).toEqual(bodies(list.slice(0, taken + 1)));
      expect(device().storedRevocations()).toEqual(list.slice(taken));
      server.logoutsLeft = Infinity;

      const second = freshProcess();
      await second.restoreSession();
      await settle();

      expect(second.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
      expect(revoked()).toEqual(bodies(list.slice(taken)));
      expect(device().storedRevocations()).toEqual([]);
    },
  );

  // Only a 429 speaks for the revokes that follow: any other answer, or none, is about one of them.
  it.each([
    [400, "taken off"],
    [401, "kept"],
    [403, "kept"],
    [404, "kept"],
    [422, "taken off"],
    [500, "kept"],
    [503, "kept"],
  ])(
    "every revoke of the start answered %i (its entry %s): it does not stop there, and sends each one once (#905 review)",
    async (status, entry) => {
      const server = await signedInAsA();
      const list = ["refresh-x1", "refresh-x2"];
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
      server.logoutStatus = status;

      await freshProcess().restoreSession();
      await settle();

      expect(revoked()).toEqual(bodies(list));
      expect(device().storedRevocations()).toEqual(entry === "kept" ? list : []);
    },
  );

  it("a start with no signal: its revokes get no answer, and 'Try again' on the offline screen sends them all (#905 review)", async () => {
    const server = await signedInAsA();
    const list = ["refresh-x1", "refresh-x2"];
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
    server.down = true;
    const session = freshProcess();
    await session.restoreSession();
    await settle();
    expect(session.sessionStore.getState()).toMatchObject({ restoreFailure: "offline" });
    expect(revoked()).toEqual(bodies(list));
    server.down = false;
    fetchMock.mockClear();

    await session.restoreSession();
    await settle();

    expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(revoked()).toEqual(bodies(list));
    expect(device().storedRevocations()).toEqual([]);
  });

  // Its status arrives, its body never does: the list waits for the timeout, then goes on as it
  // does after that status.
  it.each([
    [503, "the others are sent, and it stays for the next start", 3, ["refresh-x1"]],
    [404, "the others are sent, and it stays for the next start", 3, ["refresh-x1"]],
    [422, "the others are sent, and it is off the list", 3, []],
    [429, "no other is sent", 1, ["refresh-x1", "refresh-x2", "refresh-x3"]],
  ])("a start's revoke answered %i whose body stalls: %s (#933)", async (status, _, sent, left) => {
    jest.useFakeTimers();
    await signedInAsA();
    const list = ["refresh-x1", "refresh-x2", "refresh-x3"];
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
    const serveNow = fetchMock.getMockImplementation();
    fetchMock.mockImplementation(async (url, init) => {
      if (!serveNow) throw new Error("no server");
      if (!String(init?.body).includes('"refresh-x1"')) return serveNow(url, init);
      return heldBody(errorResponse(status, "unavailable"), init);
    });
    const session = freshProcess();
    await session.restoreSession();
    await jest.advanceTimersByTimeAsync(configMock.apiConfig.timeoutMs - 1);
    expect(revoked()).toEqual(bodies(["refresh-x1"]));
    await jest.advanceTimersByTimeAsync(1);

    expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(revoked()).toEqual(bodies(list.slice(0, sent)));
    expect(device().storedRevocations()).toEqual(left);
  });

  it("a revoke carries no bearer, with another account on screen (#880)", async () => {
    await signedInAsA();
    await signIn(ACCOUNT_B);
    await settle();

    expect(sessionStore.getState()).toMatchObject({ user: ACCOUNT_B, accessToken: "access-2" });
    const [revoke] = callsTo(fetchMock, LOGOUT);
    expect(callBody(revoke)).toEqual({ refresh_token: "refresh-a1" });
    expect(callHeader(revoke, "Authorization")).toBeUndefined();
  });

  it("killed as the logout's delete lands, before its revoke leaves: the next start sends it", async () => {
    const server = await signedInAsA();
    let atKill: ReturnType<typeof snapshotSecureStore> | null = null;
    const remove = secureStoreMock.deleteItemAsync.getMockImplementation();
    secureStoreMock.deleteItemAsync.mockImplementation(async (key: string) => {
      await remove?.(key);
      if (key === REFRESH_TOKEN_KEY) atKill ??= snapshotSecureStore();
    });
    server.down = true; // the old process reaches nothing from the kill on
    try {
      await logout();
      await settle();
    } finally {
      if (remove) secureStoreMock.deleteItemAsync.mockImplementation(remove);
    }
    server.down = false;
    if (!atKill) throw new Error("the token was never deleted");

    const next = freshProcess(atKill);
    await next.restoreSession();
    await settle();

    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);
  });

  // One failed call does not cost the revoke (#880): the list is tried again before the token goes,
  // and once more as its revoke leaves.
  it.each([
    ["one read of the list fails", () => failReads(REVOCATIONS_KEY, 1), "deleted"],
    ["one write of the list fails", () => failWrites(REVOCATIONS_KEY, 1), "deleted"],
    ["two reads in a row fail", () => failReads(REVOCATIONS_KEY, 2), "ended"],
    ["two writes in a row fail", () => failWrites(REVOCATIONS_KEY, 2), "ended"],
  ])(
    "a logout whose revoke is never answered, and %s: the next start sends it",
    async (_what, fail, killed) => {
      const server = await signedInAsA();
      const session = freshProcess();
      await session.restoreSession(); // rotates A to "refresh-a1.2"
      await settle();
      server.dropLogouts = true;
      fail();
      const changes = watchStore();
      void session.logout();
      await settle();
      const deleted = changes.find((now) => !now.has(REFRESH_TOKEN_KEY));
      if (!deleted) throw new Error("the token was never deleted");
      server.dropLogouts = false;

      // Killed as the token's delete lands, or once the logout has done all it does.
      const next = freshProcess(killed === "deleted" ? deleted : undefined);
      await next.restoreSession();
      await settle();

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
      expect(server.live(user)).toBe(0);
      expect(device().storedRevocations()).toEqual([]);
    },
  );

  it("a logout answered 503, the list unreadable until its revoke left: the token goes on it after the answer, and the next start sends it (#880)", async () => {
    const server = await signedInAsA();
    const session = freshProcess();
    await session.restoreSession(); // rotates A to "refresh-a1.2"
    await settle();
    server.logoutStatus = 503;
    failReads(REVOCATIONS_KEY, 3); // the logout's two tries, then the one as its revoke leaves
    await session.logout();
    await settle();
    expect(device().storedRevocations()).toEqual(["refresh-a1.2"]);
    server.logoutStatus = null;

    await freshProcess().restoreSession();
    await settle();
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
    expect(server.live(user)).toBe(0);
  });

  it("a sign-in whose session cannot be committed, killed as its token goes: it is on the list by then, and the next start revokes it (#880)", async () => {
    const server = await signedInAsA();
    const session = freshProcess();
    await session.restoreSession();
    await settle();
    server.dropLogouts = true;
    failWrites(SESSION_GENERATION_KEY, 1);
    const changes = watchStore();
    await Promise.race([signInOn(session, ACCOUNT_B).catch(() => undefined), settle()]);
    await settle();
    const deleted = changes.find((now) => !now.has(REFRESH_TOKEN_KEY));
    if (!deleted) throw new Error("the token was never deleted");
    server.dropLogouts = false;

    const next = freshProcess(deleted);
    await next.restoreSession();
    await settle();
    expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(server.live(ACCOUNT_B)).toBe(0);
    expect(server.live(user)).toBe(0);
  });

  it("a sign-in answered after a logout began, its revoke answered 503: the next start revokes it", async () => {
    const server = await signedInAsA();
    server.logoutStatus = 503;
    const signingB = signIn(ACCOUNT_B);
    const leavingA = logout(); // before B's answer: B's session is not this device's to keep
    await expect(signingB).rejects.toMatchObject({ name: "SessionExpiredError" });
    await leavingA;
    await settle();
    expect([...storedRevocations()].sort()).toEqual(["refresh-a1", "refresh-b2"]);
    server.logoutStatus = null;

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(server.live(user)).toBe(0);
    expect(server.live(ACCOUNT_B)).toBe(0);
    expect(device().storedRevocations()).toEqual([]);
  });

  it("the start sends the list once its session is settled: the refresh goes first", async () => {
    await signedInAsA();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-earlier"]));

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(fetchMock.mock.calls.map(callPath)).toEqual([REFRESH, LOGOUT]);
  });

  it("a refresh the server refuses (401): its token is not kept for a revoke, and no start sends one", async () => {
    await signedInAsA();
    await refreshSession(); // rotates A to "refresh-a1.2"
    seedRefreshToken("refresh-a1"); // a token the server no longer takes
    await expect(refreshSession()).rejects.toMatchObject({ name: "SessionExpiredError" });
    await settle();
    expect(storedRefreshToken()).toBeNull();
    expect(storedRevocations()).toEqual([]);

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(revoked()).toEqual([]);
  });

  // Its answer rotated A's token: the new one takes the old one's place on the list, in one write
  // (#880), so no kill leaves both for the next start to send.
  it.each([
    ["before its write of the list", 0, "refresh-a1"],
    ["after it, with the revokes in flight", 1, "refresh-a1.2"],
  ])(
    "a refresh answered after B replaced A, killed %s: one of A's tokens is on the list, and the next start revokes A once with it",
    async (_when, kill, left) => {
      const server = await signedInAsA();
      server.dropLogouts = true;
      // The server rotated A's token; its answer comes back once B has replaced A.
      const answer = holdAnswer(REFRESH, "refresh-a1");
      void refreshSession().catch(() => undefined);
      await settle();
      await signIn(ACCOUNT_B); // B's write puts A's "refresh-a1" on the list
      await settle();
      const kept = [snapshotSecureStore()];
      const changes = watchStore();
      answer();
      await settle();
      kept.push(...changes);
      // Every store write from the answer on: that one.
      expect(kept.map((store) => store.get(REVOCATIONS_KEY))).toEqual([
        '["refresh-a1"]',
        '["refresh-a1.2"]',
      ]);
      server.dropLogouts = false;

      const next = freshProcess(kept[kill]);
      await next.restoreSession();
      await settle();

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
      expect(revoked()).toEqual([{ refresh_token: left }]);
      expect(server.live(user)).toBe(0);
      expect(device().storedRevocations()).toEqual([]);
    },
  );

  it.each([
    ["delete", secureStoreMock.deleteItemAsync],
    ["read", secureStoreMock.getItemAsync], // it may be the stored one: nothing says it is not
  ])(
    "an old token the device cannot %s is on the list with the new one: no start signs in from it (#880)",
    async (_what, call) => {
      await signedInAsA();
      call.mockImplementationOnce(async () => {
        throw new Error("keychain busy");
      });
      await refreshTokenStorage.retire("refresh-a1", "refresh-a1.2");
      expect(storedRefreshToken()).toBe("refresh-a1");
      expect(storedRevocations()).toEqual(["refresh-a1", "refresh-a1.2"]);

      const next = freshProcess();
      await next.restoreSession();

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
      expect(device().storedRefreshToken()).toBeNull();
    },
  );

  it("the list keeps the newest 20 tokens: the oldest goes, said in the log without a token", async () => {
    for (let n = 1; n <= 20; n += 1) await revocationStorage.add(`refresh-old-${n}`);
    expect(console.warn).not.toHaveBeenCalled();
    await revocationStorage.add("refresh-old-21");

    expect(storedRevocations()).toEqual(
      Array.from({ length: 20 }, (_, index) => `refresh-old-${index + 2}`),
    );
    expect(jest.mocked(console.warn).mock.calls).toEqual([
      ["Revoke list full: oldest entries dropped (1)"],
    ]);
  });

  it("the discard of a refused sign-in's token puts it on the list before the delete", async () => {
    seedRefreshToken("refresh-refused");
    await refreshTokenStorage.discard("refresh-refused");
    expect(storedRefreshToken()).toBeNull();
    expect(storedRevocations()).toEqual(["refresh-refused"]);
  });
});

// The rate limit is the server's word to the whole launch, whichever of its revokes got it: the
// rest of the list would be refused too, or would use up the window the person's own logout needs.
describe("once a revoke is answered 429, this launch sends no more of the list (#905 review)", () => {
  /** A's logout, cut off by a kill before or after its take had `listed` A's token, `older` waiting. */
  async function killedInLogout(older: string[], listed: boolean): Promise<Server> {
    const server = await signedInAsA();
    await signOutIntentStorage.record();
    const list = listed ? [...older, "refresh-a1"] : older;
    if (list.length > 0) {
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
    }
    return server;
  }

  /** The next launch, its server taking every logout again: it sends `tokens`, and the session of `account` is over. */
  async function nextLaunchSends(
    server: Server,
    tokens: string[],
    account: typeof user = user,
  ): Promise<void> {
    server.logoutsLeft = Infinity;
    const next = freshProcess();
    await next.restoreSession();
    await settle();
    expect(revoked()).toEqual(bodies(tokens));
    expect(device().storedRevocations()).toEqual([]);
    expect(server.live(account)).toBe(0);
  }

  // The start's refresh rotates A's token for the logout's tasks: "refresh-a1.2" is the one revoked.
  it.each([
    ["nothing else waiting, its token not listed yet", [], false],
    ["an older entry waiting, its token not listed yet", ["refresh-x1"], false],
    ["nothing else waiting, its token on the list", [], true],
    ["an older entry waiting, its token on the list", ["refresh-x1"], true],
  ])(
    "a start that finishes an interrupted logout, every revoke refused (%s): one request, the device signed out, all kept for the next launch",
    async (_what, older, listed) => {
      const server = await killedInLogout(older, listed);
      server.logoutsLeft = 0;

      const session = freshProcess();
      await session.restoreSession();
      await settle();

      expect(revoked()).toEqual(bodies(["refresh-a1.2"]));
      expect(session.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(device().storedRefreshToken()).toBeNull();
      expect(device().storedRevocations()).toEqual([...older, "refresh-a1.2"]);
      expect(server.live(user)).toBe(1);
      await nextLaunchSends(server, [...older, "refresh-a1.2"]);
    },
  );

  it.each([
    ["not listed yet", false],
    ["on the list already", true],
  ])(
    "the interrupted logout's revoke alone refused, two older entries waiting (its token %s): one request, and all three kept",
    async (_where, listed) => {
      const older = ["refresh-x1", "refresh-x2"];
      const server = await killedInLogout(older, listed);
      server.logoutsRefused = 1; // the ones after it would be taken
      const answer = holdAnswer(LOGOUT, "refresh-a1.2");

      const session = freshProcess();
      const starting = session.restoreSession();
      await settle();
      // In flight: the token is off the device, and on the list with the others.
      expect(revoked()).toEqual(bodies(["refresh-a1.2"]));
      expect(device().storedRefreshToken()).toBeNull();
      expect(device().storedRevocations()).toEqual([...older, "refresh-a1.2"]);
      answer();
      await starting;
      await settle();

      expect(revoked()).toEqual(bodies(["refresh-a1.2"]));
      expect(session.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(device().storedRevocations()).toEqual([...older, "refresh-a1.2"]);
      expect(server.live(user)).toBe(1);
      await nextLaunchSends(server, [...older, "refresh-a1.2"]);
    },
  );

  it.each([
    ["204", null, ["refresh-a1.2", "refresh-x1"], []],
    // A server failure is no rate limit: every entry is tried, that token among them.
    ["503", 503, ["refresh-a1.2", "refresh-x1", "refresh-a1.2"], ["refresh-x1", "refresh-a1.2"]],
  ])(
    "the interrupted logout's revoke answered %s: the older entry goes out in the same launch",
    async (_answer, status, sent, left) => {
      const server = await killedInLogout(["refresh-x1"], false);
      server.logoutStatus = status;

      await freshProcess().restoreSession();
      await settle();

      expect(revoked()).toEqual(bodies(sent));
      expect(device().storedRevocations()).toEqual(left);
    },
  );

  it.each([
    ["its token cannot be deleted", "delete"],
    ["a forgetter throws", "forget"],
  ])(
    "the interrupted logout's revoke refused, and %s: the launch still sends nothing more",
    async (_what, fails) => {
      const server = await killedInLogout(["refresh-x1"], false);
      server.logoutsRefused = 1;
      const session = freshProcess();
      if (fails === "forget") {
        session.onSignOut(() => {
          throw new Error("account-data cleanup failure");
        });
      } else {
        const store = device().secureStoreMock;
        const remove = store.deleteItemAsync.getMockImplementation();
        store.deleteItemAsync.mockImplementation(async (name: string) => {
          if (name === REFRESH_TOKEN_KEY) throw new Error("keychain busy");
          await remove?.(name);
        });
      }

      await session.restoreSession();
      await settle();

      expect(session.sessionStore.getState()).toMatchObject({
        status: "signedOut",
        cleanupPending: fails === "delete",
      });
      expect(revoked()).toEqual(bodies(["refresh-a1.2"]));
      expect(device().storedRevocations()).toEqual(["refresh-x1", "refresh-a1.2"]);
    },
  );

  it("B signs in while the start refreshes A, and the refused refresh's revoke is answered 429: the list waits", async () => {
    const server = await signedInAsA();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-x1"]));
    server.logoutsLeft = 1; // the revoke of the token B's sign-in replaced
    const answer = holdAnswer(REFRESH, "refresh-a1");

    const session = freshProcess();
    const starting = session.restoreSession();
    await settle();
    await signInOn(session, ACCOUNT_B);
    await settle();
    answer();
    await starting;
    await settle();

    expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(revoked()).toEqual(bodies(["refresh-a1", "refresh-a1.2"]));
    expect(device().storedRevocations()).toEqual(["refresh-x1", "refresh-a1.2"]);
    await nextLaunchSends(server, ["refresh-x1", "refresh-a1.2"]);
  });

  /** What the person does in a session the start restored, the one token that revokes, and its account. */
  type Act = [
    what: string,
    act: (session: ReturnType<typeof freshProcess>) => Promise<unknown>,
    token: string,
    account: typeof user,
  ];
  const signsOut: Act = ["A signs out", (session) => session.logout(), "refresh-a1.2", user];
  const signsInOverA: Act = [
    "B signs in over A",
    (session) => signInOn(session, ACCOUNT_B),
    "refresh-a1.2",
    user,
  ];
  const cannotBeStored: Act = [
    "B signs in and the device cannot store it",
    async (session) => {
      failWrites(REFRESH_TOKEN_KEY, 1);
      await expect(signInOn(session, ACCOUNT_B)).rejects.toThrow("keychain busy");
    },
    "refresh-b3",
    ACCOUNT_B,
  ];

  it.each([signsOut, signsInOverA, cannotBeStored])(
    "%s while the list is being sent, and that revoke is answered 429: the one in flight is the last of the list",
    async (_what, act, token, account) => {
      const server = await signedInAsA();
      const list = ["refresh-x1", "refresh-x2"];
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
      const answer = holdAnswer(LOGOUT, "refresh-x1");

      const session = freshProcess();
      await session.restoreSession();
      await settle();
      server.logoutsRefused = 1;
      await act(session);
      await settle();
      answer(); // taken by the server
      await settle();

      expect(revoked()).toEqual(bodies(["refresh-x1", token]));
      expect(device().storedRevocations()).toEqual(["refresh-x2", token]);
      await nextLaunchSends(server, ["refresh-x2", token], account);
    },
  );

  // The list alone waits: a session the person lets go of now is still revoked now.
  it.each([signsOut, signsInOverA, cannotBeStored])(
    "%s after it: that revoke is still sent, and answered 204 it does not start the list again",
    async (_what, act, token, account) => {
      const server = await signedInAsA();
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-x1"]));
      server.logoutsRefused = 1;

      const session = freshProcess();
      await session.restoreSession();
      await settle();
      await act(session);
      await settle();

      expect(revoked()).toEqual(bodies(["refresh-x1", token]));
      expect(server.live(account)).toBe(0);
      expect(device().storedRevocations()).toEqual(["refresh-x1"]);
    },
  );

  it("a refresh of A is answered after it, once B has signed in: both of A's revokes are still sent", async () => {
    const server = await signedInAsA();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-x1"]));
    server.logoutsRefused = 1;
    const session = freshProcess();
    await session.restoreSession();
    await settle();
    const answer = holdAnswer(REFRESH, "refresh-a1.2");
    void session.refreshSession().catch(() => undefined);
    await settle();
    await signInOn(session, ACCOUNT_B);
    await settle();

    answer();
    await settle();

    expect(revoked()).toEqual(bodies(["refresh-x1", "refresh-a1.2", "refresh-a1.2.3"]));
    expect(server.live(user)).toBe(0);
    expect(device().storedRevocations()).toEqual(["refresh-x1"]);
  });

  it("'Try again' on the offline screen does not start the list again: it waits for the next launch", async () => {
    const server = await signedInAsA();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-x1"]));
    server.logoutsRefused = 1;
    const session = freshProcess();
    const serveNow = fetchMock.getMockImplementation();
    fetchMock.mockImplementation(async (url, init) => {
      if (!serveNow) throw new Error("no server");
      if (new URL(url).pathname === REFRESH) return errorResponse(503, "unavailable");
      return serveNow(url, init);
    });
    await session.restoreSession();
    await settle();
    expect(session.sessionStore.getState()).toMatchObject({ restoreFailure: "offline" });
    if (serveNow) fetchMock.mockImplementation(serveNow); // the server refreshes tokens again

    await session.restoreSession();
    await settle();

    expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(revoked()).toEqual(bodies(["refresh-x1"]));
    expect(device().storedRevocations()).toEqual(["refresh-x1"]);
  });
});

// Every restore goes over the list on its own. One that comes while another is still sending it
// ("Try again" on the offline screen) finds the same entries there.
describe("a restore does not send again a revoke in flight or answered for good (#906)", () => {
  const list = ["refresh-x1", "refresh-x2", "refresh-x3"];

  /** How many revokes were sent of each of `tokens`. */
  const sends = (tokens = list): number[] =>
    tokens.map((token) => {
      const [body] = bodies([token]);
      return revoked().filter((sent) => JSON.stringify(sent) === JSON.stringify(body)).length;
    });

  const failed = (): Response => errorResponse(503, "unavailable");

  /** The next revokes of `token` get `answers`, one each, unless the request gives up first. */
  function answersFor(token: string, ...answers: (Response | Promise<Response>)[]): void {
    const serveNow = fetchMock.getMockImplementation();
    fetchMock.mockImplementation(async (url, init) => {
      const own = new URL(url).pathname === LOGOUT && String(init?.body).includes(`"${token}"`);
      const answer = own ? answers.shift() : undefined;
      if (answer) return Promise.race([answer, neverAnswers(url, init)]);
      if (!serveNow) throw new Error("no server");
      return serveNow(url, init);
    });
  }

  /**
   * A start that finds the server failing (503) and so lands on the offline screen, while it sends
   * the list (`entries`): the revoke of `out` waits for the answer a test gives it. The server
   * works again once this returns.
   */
  async function offlineStart(out: string, entries = list, signedIn = signedInAsA) {
    const server = await signedIn();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(entries));
    server.logoutStatus = 503;
    const answer = deferred<Response>();
    answersFor(out, answer.promise);
    const serveNow = fetchMock.getMockImplementation();
    let failing = true;
    fetchMock.mockImplementation(async (url, init) => {
      if (failing && new URL(url).pathname === REFRESH) return failed();
      if (!serveNow) throw new Error("no server");
      return serveNow(url, init);
    });
    const session = freshProcess();
    await session.restoreSession();
    await settle();
    expect(session.sessionStore.getState()).toMatchObject({ restoreFailure: "offline" });
    failing = false;
    server.logoutStatus = null;
    return { session, answer, server };
  }

  it.each<[string, (answer: ReturnType<typeof deferred<Response>>) => void, number, string[]]>([
    ["204", (answer) => answer.resolve(jsonResponse(204)), 1, []],
    ["400", (answer) => answer.resolve(errorResponse(400, "bad_request")), 1, []],
    ["422", (answer) => answer.resolve(errorResponse(422, "invalid")), 1, []],
    // Not ended by that answer: "Try again" tries it once more, as it does any other left there.
    ["404", (answer) => answer.resolve(errorResponse(404, "not_found")), 2, []],
    ["503", (answer) => answer.resolve(failed()), 2, []],
    ["nothing", (answer) => answer.reject(new TypeError("Network request failed")), 2, []],
    ["429", (answer) => answer.resolve(errorResponse(429, "rate_limited")), 1, ["refresh-x1"]],
  ])(
    "'Try again' on the offline screen with a revoke of the start in flight: the others go at once, once in all; that one then gets %s",
    async (_answer, answerWith, times, left) => {
      const { session, answer } = await offlineStart("refresh-x1");
      expect(sends()).toEqual([1, 0, 0]);

      await session.restoreSession();
      await settle();
      expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
      expect(sends()).toEqual([1, 1, 1]);
      expect(device().storedRevocations()).toEqual(["refresh-x1"]);
      answerWith(answer);
      await settle();

      expect(sends()).toEqual([times, 1, 1]);
      expect(device().storedRevocations()).toEqual(left);
    },
  );

  it("an entry that got no final answer before 'Try again' goes again at once", async () => {
    const { session, answer } = await offlineStart("refresh-x2");
    expect(sends()).toEqual([1, 1, 0]);

    await session.restoreSession();
    await settle();
    expect(sends()).toEqual([2, 1, 1]);
    answer.resolve(jsonResponse(204));
    await settle();

    expect(sends()).toEqual([2, 1, 1]);
    expect(device().storedRevocations()).toEqual([]);
  });

  it("what fails for one of two restores while both go over the list, the other tries again", async () => {
    const { session, answer } = await offlineStart("refresh-x1");
    const second = deferred<Response>();
    answersFor("refresh-x2", second.promise);
    answersFor("refresh-x3", failed());
    await session.restoreSession();
    await settle();
    expect(sends()).toEqual([1, 1, 0]);

    answer.resolve(jsonResponse(204)); // the start goes on, to the third
    await settle();
    expect(sends()).toEqual([1, 1, 1]);
    expect(device().storedRevocations()).toEqual(["refresh-x2", "refresh-x3"]);
    second.resolve(failed());
    await settle();

    // The second again by the start, the third by "Try again".
    expect(sends()).toEqual([1, 2, 2]);
    expect(device().storedRevocations()).toEqual([]);
  });

  it.each([
    ["once", 1, 2, []],
    ["twice", 2, 3, []],
    ["every time", 9, 4, ["refresh-x1"]],
  ])(
    "three restores wait for a revoke of the start, and it fails %s: one at a time tries it again, each at most once",
    async (_when, failures, times, left) => {
      const { session, answer } = await offlineStart("refresh-x1");
      answersFor("refresh-x1", ...Array.from({ length: failures - 1 }, failed));
      for (let taps = 0; taps < 3; taps += 1) await session.restoreSession();
      await settle();
      expect(sends()).toEqual([1, 1, 1]);
      answer.resolve(failed());
      await settle();

      expect(sends()).toEqual([times, 1, 1]);
      expect(device().storedRevocations()).toEqual(left);
    },
  );

  it("with every revoke answered 503, two restores send each entry twice, not more: one that waited does not start over", async () => {
    const { session, answer } = await offlineStart("refresh-x1");
    for (const token of list) answersFor(token, failed(), failed());
    await session.restoreSession();
    await settle();
    expect(sends()).toEqual([1, 1, 1]);
    answer.resolve(failed());
    await settle();

    expect(sends()).toEqual([2, 2, 2]);
    expect(device().storedRevocations()).toEqual(list);
  });

  it("a revoke with no answer holds back its own token only, and goes again once its request times out", async () => {
    jest.useFakeTimers({ advanceTimers: true });
    try {
      const { session } = await offlineStart("refresh-x1");
      const second = deferred<Response>();
      answersFor("refresh-x2", second.promise);
      await session.restoreSession();
      await settle();
      await session.restoreSession();
      await settle();
      expect(sends()).toEqual([1, 1, 1]);
      second.resolve(failed());
      await settle();
      expect(sends()).toEqual([1, 2, 1]);
      expect(device().storedRevocations()).toEqual(["refresh-x1"]);

      await jest.advanceTimersByTimeAsync(configMock.apiConfig.timeoutMs);

      expect(sends()).toEqual([2, 2, 1]);
      expect(device().storedRevocations()).toEqual([]);
    } finally {
      jest.useRealTimers();
    }
  });

  // Its headers are not the end of an answer: the revoke is in flight until its request ends (#933).
  it.each<[number, string, number, number, string[]]>([
    [200, "it goes again and ends the session", 2, 0, []],
    [404, "it goes again and ends the session", 2, 0, []],
    [503, "it goes again and ends the session", 2, 0, []],
    [422, "it is refused for good, and off the list", 1, 1, []],
    [429, "it stays on the list for the next process", 1, 1, ["refresh-a1"]],
  ])(
    "'Try again' while the body of a %i to the start's revoke of a live session stalls: nothing goes beside it, and at its timeout %s",
    async (status, _then, times, live, left) => {
      jest.useFakeTimers({ advanceTimers: true });
      try {
        const entries = ["refresh-a1", "refresh-x2", "refresh-x3"];
        const { session, answer, server } = await offlineStart("refresh-a1", entries, async () => {
          const signedIn = await signedInAsA();
          signedIn.logoutStatus = 503;
          await signIn(ACCOUNT_B); // over A, whose session stays live on the server
          await settle();
          return signedIn;
        });
        const [[, request]] = callsTo(fetchMock, LOGOUT);
        answer.resolve(heldBody(jsonResponse(status, { error: { code: "never_read" } }), request));
        await settle();

        await session.restoreSession();
        await settle();
        expect(session.sessionStore.getState()).toMatchObject({ user: ACCOUNT_B });
        expect(sends(entries)).toEqual([1, 1, 1]);
        expect(server.live(user)).toBe(1);
        expect(device().storedRevocations()).toEqual(["refresh-a1"]);

        await jest.advanceTimersByTimeAsync(configMock.apiConfig.timeoutMs);

        expect(sends(entries)).toEqual([times, 1, 1]);
        expect([server.live(user), server.live(ACCOUNT_B)]).toEqual([live, 1]);
        expect(device().storedRevocations()).toEqual(left);
      } finally {
        jest.useRealTimers();
      }
    },
  );

  it("a 429 while two restores each have a revoke in flight: the rest stays on the list", async () => {
    const { session, answer } = await offlineStart("refresh-x1");
    const second = deferred<Response>();
    answersFor("refresh-x2", second.promise);
    await session.restoreSession();
    await settle();
    answer.resolve(errorResponse(429, "rate_limited"));
    await settle();
    second.resolve(jsonResponse(204));
    await settle();

    expect(sends()).toEqual([1, 1, 0]);
    expect(device().storedRevocations()).toEqual(["refresh-x1", "refresh-x3"]);
  });

  it("two restores at once (Android builds the screens again as the app starts): each entry goes once", async () => {
    await signedInAsA();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
    const session = freshProcess();

    await Promise.all([session.restoreSession(), session.restoreSession()]);
    await settle();

    expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(sends()).toEqual([1, 1, 1]);
    expect(device().storedRevocations()).toEqual([]);
  });

  it("its read of the list comes back once the start has sent it all: it names every entry still, and none goes again", async () => {
    const { session, answer } = await offlineStart("refresh-x1");
    const store = device().secureStoreMock;
    const read = store.getItemAsync.getMockImplementation();
    const slow = deferred<void>();
    // Its own read, after the two its restore makes.
    let reads = 0;
    store.getItemAsync.mockImplementation(async (key: string) => {
      const value = (await read?.(key)) ?? null;
      if (key === REVOCATIONS_KEY && (reads += 1) === 3) await slow.promise;
      return value;
    });
    await session.restoreSession();
    await settle();
    expect(reads).toBe(3);
    answer.resolve(jsonResponse(204));
    await settle();
    expect(sends()).toEqual([1, 1, 1]);

    slow.resolve();
    await settle();

    expect(sends()).toEqual([1, 1, 1]);
    expect(device().storedRevocations()).toEqual([]);
  });

  it("the start's revoke in flight and a logout's own both fail: the second restore tries each again", async () => {
    const server = await signedInAsA();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(list));
    const [first, own] = [deferred<Response>(), deferred<Response>()];
    answersFor("refresh-x1", first.promise);
    answersFor("refresh-a1.2", own.promise);
    const session = freshProcess();
    await session.restoreSession();
    await settle();
    const leaving = session.logout();
    await settle();
    // refresh-a1.2 was not on the list when the start read it.
    const all = [...list, "refresh-a1.2"];
    expect(sends(all)).toEqual([1, 0, 0, 1]);

    await session.restoreSession();
    await settle();
    expect(sends(all)).toEqual([1, 1, 1, 1]);
    first.resolve(failed());
    await settle();
    expect(sends(all)).toEqual([2, 1, 1, 1]);
    own.resolve(failed());
    await leaving;
    await settle();

    expect(sends(all)).toEqual([2, 1, 1, 2]);
    expect(server.live(user)).toBe(0);
    expect(device().storedRevocations()).toEqual([]);
  });

  // The other senders of a revoke, none of which waits for one in flight.
  type Session = ReturnType<typeof freshProcess>;
  const senders: [string, (session: Session) => Promise<unknown>, string][] = [
    ["a logout", (session) => session.logout(), "refresh-a1.2"],
    ["a sign-in over a session", (session) => signInOn(session, ACCOUNT_B), "refresh-a1.2"],
    [
      "a sign-in the device could not store",
      async (session) => {
        failWrites(REFRESH_TOKEN_KEY, 1);
        await expect(signInOn(session, ACCOUNT_B)).rejects.toThrow("keychain busy");
      },
      "refresh-b3",
    ],
    [
      "a refresh answered after the next sign-in",
      async (session) => {
        const answered = holdAnswer(REFRESH, "refresh-a1.2");
        const refreshing = session.refreshSession().catch(() => undefined);
        await settle();
        await signInOn(session, ACCOUNT_B);
        await settle();
        fetchMock.mockClear(); // the replaced token's own revoke
        answered();
        await refreshing;
      },
      "refresh-a1.2.3",
    ],
  ];
  it.each(
    senders.flatMap(([sender, act, token]) => [
      [sender, "204", "it goes once", act, token, 1] as const,
      [sender, "503", "the restore tries it again", act, token, 2] as const,
    ]),
  )(
    "a restore while a revoke of %s is in flight, which then gets a %s: %s",
    async (_sender, status, _then, act, token, times) => {
      await signedInAsA();
      const session = freshProcess();
      await session.restoreSession();
      await settle();
      const own = deferred<Response>();
      answersFor(token, own.promise);
      const acting = act(session);
      for (let turns = 0; turns < 3; turns += 1) await settle();
      expect(revoked()).toEqual(bodies([token]));
      expect(device().storedRevocations()).toEqual([token]);

      await session.restoreSession();
      await settle();
      expect(revoked()).toEqual(bodies([token]));
      own.resolve(status === "204" ? jsonResponse(204) : failed());
      await acting;
      await settle();

      expect(sends([token])).toEqual([times]);
      expect(device().storedRevocations()).toEqual([]);
    },
  );

  // A logout sends its own at once, as ever, so the list's and its own can both be in flight.
  it.each(["the list's", "the logout's own"])(
    "two revokes of a logout's token in flight, and %s gets a 503: the next restore waits for the other",
    async (first) => {
      await signedInAsA();
      const session = freshProcess();
      await session.restoreSession();
      await settle();
      // A slow step of the logout, after its token is listed: the restore's revoke of it leaves first.
      const store = device().secureStoreMock;
      const remove = store.deleteItemAsync.getMockImplementation();
      const marker = deferred<void>();
      store.deleteItemAsync.mockImplementation(async (key: string) => {
        if (key === ONBOARDING_MARKER_KEY) await marker.promise;
        await remove?.(key);
      });
      const [ofTheList, ofTheLogout] = [deferred<Response>(), deferred<Response>()];
      answersFor("refresh-a1.2", ofTheList.promise, ofTheLogout.promise);
      const leaving = session.logout();
      await settle();
      await session.restoreSession();
      await settle();
      marker.resolve();
      await settle();
      expect(revoked()).toEqual(bodies(["refresh-a1.2", "refresh-a1.2"]));

      const [one, other] =
        first === "the list's" ? [ofTheList, ofTheLogout] : [ofTheLogout, ofTheList];
      one.resolve(failed());
      await settle();
      await session.restoreSession();
      await settle();
      expect(revoked()).toHaveLength(2);
      other.resolve(jsonResponse(204));
      await leaving;
      await settle();

      expect(revoked()).toHaveLength(2);
      expect(device().storedRevocations()).toEqual([]);
    },
  );
});

describe("this process's own sign-in and an intent the store cannot read (#798 r2 N1)", () => {
  it("its refresh goes through: the intent on the device is older than its commit", async () => {
    const server = await signedInAsA();
    const readable = unreadable(SIGN_OUT_INTENT_KEY);
    try {
      await expect(refreshSession()).resolves.toBe("access-2");
    } finally {
      readable();
    }
    expect(callsTo(fetchMock, REFRESH)).toHaveLength(1);
    expect(server.live(user)).toBe(1);
  });

  it.each([
    ["a stored session this process did not commit", "seeded"],
    ["this process's commit, once it recorded an intent", "recorded"],
    ["this process's commit, when the stored generation cannot be read either", "generation"],
  ] as const)("an intent the store cannot read stays unreadable for %s", async (_case, setup) => {
    if (setup === "seeded") {
      seedRefreshToken("refresh-1");
      await secureStoreMock.setItemAsync(SESSION_GENERATION_KEY, "gen-elsewhere");
    } else {
      await refreshTokenStorage.write("refresh-2", () => true, true);
      if (setup === "recorded") await signOutIntentStorage.record();
    }
    await secureStoreMock.setItemAsync(SIGN_OUT_INTENT_KEY, "gen-older");
    const readable =
      setup === "generation"
        ? unreadable(SIGN_OUT_INTENT_KEY, SESSION_GENERATION_KEY)
        : unreadable(SIGN_OUT_INTENT_KEY);
    try {
      expect(await signOutIntentStorage.read()).toBe("unreadable");
    } finally {
      readable();
    }
  });
});

describe("a revoke list the store cannot read is unknown, never empty (#876)", () => {
  /** A new process's revoke list. */
  function newList() {
    freshProcess();
    return jest.requireActual<typeof import("../tokenStorage")>("../tokenStorage")
      .revocationStorage;
  }

  it("an add while the list cannot be read leaves its stored bytes as they were; the entry joins it at the next read", async () => {
    const list = newList();
    await list.add("fixture-previous-entry");
    const before = bytes(REVOCATIONS_KEY);
    failReads(REVOCATIONS_KEY, 3); // the add's two tries, then the read's

    await list.add("fixture-next-entry");
    expect(bytes(REVOCATIONS_KEY)).toBe(before);
    await expect(list.read()).resolves.toBeNull();

    await expect(list.read()).resolves.toEqual(["fixture-previous-entry", "fixture-next-entry"]);
    await list.add("fixture-third-entry");
    expect(device().storedRevocations()).toEqual([
      "fixture-previous-entry",
      "fixture-next-entry",
      "fixture-third-entry",
    ]);
  });

  it("a removal while the list cannot be read is held as well: the list is not written, and loses the token at the next write", async () => {
    const list = newList();
    await list.add("fixture-a");
    await list.add("fixture-b");
    const before = bytes(REVOCATIONS_KEY);
    failReads(REVOCATIONS_KEY, 1);

    await list.remove("fixture-a");
    expect(bytes(REVOCATIONS_KEY)).toBe(before);

    await expect(list.read()).resolves.toEqual(["fixture-b"]);
    await list.add("fixture-c");
    expect(device().storedRevocations()).toEqual(["fixture-b", "fixture-c"]);
  });

  it.each([
    ["not JSON", "{oops"],
    ["not a list", '{"tokens":["refresh-a1"]}'],
    ["an entry that is not a token", '["refresh-x",7]'],
  ])(
    "a stored list that cannot be parsed (%s): its bytes are set aside as they were, and the stored session is revoked, never restored",
    async (_what, unparsed) => {
      const server = await signedInAsA();
      const kept = new Map(snapshotSecureStore());
      kept.set(REVOCATIONS_KEY, unparsed);

      const session = freshProcess(kept);
      await session.restoreSession();
      await settle();

      expect(session.sessionStore.getState().status).toBe("signedOut");
      expect(device().storedRefreshToken()).toBeNull();
      expect(bytes(UNPARSED_KEY)).toBe(unparsed);
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
      expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
      expect(server.live(user)).toBe(0);
    },
  );

  it("a list that cannot be parsed while another is already set aside: the newest takes its place; the stored session is ended once, and the next sign-in is kept (#880)", async () => {
    const server = await signedInAsA();
    const kept = new Map(snapshotSecureStore());
    kept.set(REVOCATIONS_KEY, "{oops");
    kept.set(UNPARSED_KEY, "[earlier");

    const session = freshProcess(kept);
    await session.restoreSession();
    await settle();

    expect(session.sessionStore.getState()).toMatchObject({
      status: "signedOut",
      restoreFailure: null,
    });
    expect(bytes(UNPARSED_KEY)).toBe("{oops");
    expect(device().storedRevocations()).toEqual([]);
    expect(device().storedRefreshToken()).toBeNull();
    expect(callsTo(fetchMock, REFRESH)).toEqual([]);
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
    expect(server.live(user)).toBe(0);

    await session.login({ email: ACCOUNT_B.email, password: "fixture-password" });
    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(revoked()).toEqual([]);
  });

  it("a start whose read of the list fails: signed out, nothing sent or deleted, even when the refresh could read it; the next start restores", async () => {
    const server = await signedInAsA();
    const first = freshProcess();
    failReads(REVOCATIONS_KEY, 1);

    await first.restoreSession();
    await settle();

    expect(first.sessionStore.getState()).toMatchObject({
      status: "signedOut",
      restoreFailure: null,
    });
    expect(device().storedRefreshToken()).toBe("refresh-a1");
    expect(callsTo(fetchMock, REFRESH)).toEqual([]);
    expect(revoked()).toEqual([]);

    const second = freshProcess();
    await second.restoreSession();
    await settle();
    expect(second.sessionStore.getState().user?.email).toBe(user.email);
    expect(server.live(user)).toBe(1);
  });

  it("while the list cannot be read, a refresh no logout asked for sends nothing: a background one after that start shows no account", async () => {
    await signedInAsA();
    const next = freshProcess();
    failReads(REVOCATIONS_KEY);
    await next.restoreSession();
    await settle();

    await expect(next.refreshSession()).rejects.toThrow();
    await settle();

    expect(next.sessionStore.getState().status).toBe("signedOut");
    expect(callsTo(fetchMock, REFRESH)).toEqual([]);
    expect(device().storedRefreshToken()).toBe("refresh-a1");
  });
});

// The Vault's notes on #876 (#880): a list the device cannot use costs one sign-in, which writes it
// over, and a session is on the list only while the device lets go of it, or its removal waits.
describe("a revoke list the device cannot use has a way back (#880 N1)", () => {
  // The bytes of an entry the store cannot open: each read of it fails until it is written again.
  const DAMAGED = "damaged-entry";

  /** A new process on what the device kept, reads of its damaged entries failing. */
  function start(kept?: ReturnType<typeof snapshotSecureStore>): ReturnType<typeof freshProcess> {
    const session = freshProcess(kept);
    const store = device().secureStoreMock;
    const read = store.getItemAsync.getMockImplementation();
    store.getItemAsync.mockImplementation(async (name: string) => {
      const value = (await read?.(name)) ?? null;
      if (value === DAMAGED) throw new Error("could not decrypt the value");
      return value;
    });
    return session;
  }

  /** What the device keeps with A signed in, its entry of `key` holding `value`. */
  function keptWith(key: string, value: string): Map<string, string> {
    return new Map([...snapshotSecureStore(), [key, value]]);
  }

  it.each([
    ["the list alone", [REVOCATIONS_KEY]],
    ["the list and the token", [REVOCATIONS_KEY, REFRESH_TOKEN_KEY]],
  ])(
    "the store cannot open %s: Welcome with nothing sent or deleted; a sign-in lasts past its first token, and the next start restores it",
    async (_what, damaged) => {
      const server = await signedInAsA();
      const kept = new Map(snapshotSecureStore());
      for (const key of damaged) kept.set(key, DAMAGED);

      const first = start(kept);
      await first.restoreSession();
      await settle();
      expect(first.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(fetchMock).not.toHaveBeenCalled();
      expect(device().snapshotSecureStore()).toEqual(kept);

      server.dropLogouts = true; // the old session's revoke is not answered in this process
      await signInOn(first, ACCOUNT_B);
      expect(bytes(REVOCATIONS_KEY)).not.toBe(DAMAGED);
      await expect(first.refreshSession()).resolves.toBe("access-3");
      server.dropLogouts = false;

      const next = start();
      await next.restoreSession();
      await settle();

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
      expect(server.live(ACCOUNT_B)).toBe(1);
      // The replaced session went on the new list. A token that cannot be read cannot be revoked.
      const readable = !damaged.includes(REFRESH_TOKEN_KEY);
      expect(revoked()).toEqual(readable ? [{ refresh_token: "refresh-a1" }] : []);
      expect(server.live(user)).toBe(readable ? 0 : 1);
    },
  );

  it("reads of the list fail even once it is written: the session signed in there goes on, and the next start keeps it for one that can read", async () => {
    await signedInAsA();
    const first = freshProcess();
    failReads(REVOCATIONS_KEY);
    await first.restoreSession();
    await signInOn(first, ACCOUNT_B);
    await expect(first.refreshSession()).resolves.toBe("access-3");
    expect(first.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });

    const second = freshProcess();
    failReads(REVOCATIONS_KEY);
    await second.restoreSession();
    await settle();
    expect(second.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(fetchMock).not.toHaveBeenCalled();

    const third = freshProcess();
    await third.restoreSession();
    expect(third.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
  });

  it.each([
    ["its own write fails", () => failWrites(UNPARSED_KEY), null],
    ["the list's write fails", () => failWrites(REVOCATIONS_KEY), "{oops"],
    // The start reads the token first; the set-aside, to list it.
    ["the stored token's read fails", () => failReads(REFRESH_TOKEN_KEY, Infinity, 1), "{oops"],
    ["the app is killed before the list's write", null, "{oops"],
  ])(
    "a list that cannot be parsed, its set-aside cut off (%s): the next start ends the stored session, and the next sign-in is kept",
    async (_where, cut, setAside) => {
      const server = await signedInAsA();
      const first = freshProcess(keptWith(REVOCATIONS_KEY, "{oops"));
      server.dropLogouts = true; // killed: no revoke of its own is answered
      const changes = watchStore();
      cut?.();
      await first.restoreSession();
      await settle();
      expect(first.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      server.dropLogouts = false;

      const second = freshProcess(cut ? undefined : changes[0]);
      expect(bytes(REVOCATIONS_KEY)).toBe("{oops");
      expect(bytes(UNPARSED_KEY)).toBe(setAside);
      await second.restoreSession();
      await settle();
      expect(second.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
      expect(device().storedRefreshToken()).toBeNull();
      expect(device().storedRevocations()).toEqual([]);
      expect(bytes(UNPARSED_KEY)).toBe("{oops");
      expect(server.live(user)).toBe(0);

      await signInOn(second, ACCOUNT_B);
      const third = freshProcess();
      await third.restoreSession();
      expect(third.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    },
  );

  it.each([
    ["over A's session: with that one on it", true],
    ["with no token on the device: empty", false],
  ])(
    "the write over a damaged list fails as the sign-in ends, and its next refresh writes it (%s): the next start restores the session",
    async (_over, tokenKept) => {
      const server = await signedInAsA();
      server.dropLogouts = true; // the replaced session's revoke is not answered in this process
      const kept = keptWith(REVOCATIONS_KEY, DAMAGED);
      if (!tokenKept) kept.delete(REFRESH_TOKEN_KEY);
      const first = start(kept);
      await first.restoreSession();
      const writable = failWrites(REVOCATIONS_KEY);
      await signInOn(first, ACCOUNT_B);
      await settle();
      expect(bytes(REVOCATIONS_KEY)).toBe(DAMAGED);
      writable();

      await expect(first.refreshSession()).resolves.toBe("access-3");
      expect(device().storedRevocations()).toEqual(tokenKept ? ["refresh-a1"] : []);
      server.dropLogouts = false;

      const next = start();
      await next.restoreSession();
      await settle();
      expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
      expect(server.live(ACCOUNT_B)).toBe(1);
      expect(server.live(user)).toBe(tokenKept ? 0 : 1);
    },
  );

  it("a sign-in that read the list once, and could neither write nor read it again, writes back what it read", async () => {
    await signedInAsA();
    freshProcess(keptWith(REVOCATIONS_KEY, '["refresh-earlier"]'));
    failWrites(REVOCATIONS_KEY, 2); // the write of the replaced token, tried twice
    failReads(REVOCATIONS_KEY, Infinity, 1);
    await jest
      .requireActual<typeof import("../tokenStorage")>("../tokenStorage")
      .refreshTokenStorage.write(
        "refresh-b2",
        () => true,
        true,
        () => undefined,
      );
    expect(device().storedRevocations()).toEqual(["refresh-earlier", "refresh-a1"]);
  });

  it("a sign-in that cannot be committed does not write over a list that cannot be read", async () => {
    await signedInAsA();
    const first = freshProcess(keptWith(REVOCATIONS_KEY, '["refresh-earlier"]'));
    failReads(REVOCATIONS_KEY);
    failWrites(SESSION_GENERATION_KEY, 1);
    await first.restoreSession();
    await expect(signInOn(first, ACCOUNT_B)).rejects.toThrow("keychain busy");
    await settle();

    expect(bytes(REVOCATIONS_KEY)).toBe('["refresh-earlier"]');
  });

  it("a list that cannot be parsed, its set-aside finished by a sign-in: the new session is not on it", async () => {
    serve();
    const first = freshProcess(new Map([[REVOCATIONS_KEY, "{oops"]]));
    failWrites(REVOCATIONS_KEY, 2); // the start reads the list twice, and sets it aside each time
    await first.restoreSession();
    await settle();
    expect(bytes(REVOCATIONS_KEY)).toBe("{oops");

    await signInOn(first, user);
    expect(device().storedRevocations()).toEqual([]);
    await expect(first.refreshSession()).resolves.toBe("access-2");
  });

  it("a session signed in here and let go of since is not refreshed while the list cannot be read", async () => {
    await signedInAsA();
    // A refused sign-in's token the device could neither list nor delete.
    const session = freshProcess();
    await signInOn(session, ACCOUNT_B);
    failWrites(REVOCATIONS_KEY);
    failWrites(REFRESH_TOKEN_KEY, 1);
    await jest
      .requireActual<typeof import("../tokenStorage")>("../tokenStorage")
      .refreshTokenStorage.discard("refresh-b2");
    failReads(REVOCATIONS_KEY);

    await expect(session.refreshSession()).rejects.toMatchObject({ reason: "superseded" });
    expect(callsTo(fetchMock, REFRESH)).toEqual([]);
  });

  it("a sign-in stored while the list can be neither parsed nor written is not taken for one it lists", async () => {
    const server = await signedInAsA();
    server.dropLogouts = true;
    const first = freshProcess(keptWith(REVOCATIONS_KEY, "{oops"));
    const writable = failWrites(REVOCATIONS_KEY);
    await first.restoreSession();
    await signInOn(first, ACCOUNT_B);
    expect(bytes(REVOCATIONS_KEY)).toBe("{oops");
    writable();

    await expect(first.refreshSession()).resolves.toBe("access-3");
    expect(device().storedRevocations()).toEqual(["refresh-a1"]); // the one B replaced

    const next = freshProcess();
    await next.restoreSession();
    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
  });

  it("the list stops parsing under a session the start restored: it starts again from what the app read, and the session stays", async () => {
    const server = await signedInAsA();
    server.logoutStatus = 503; // what the list holds stays on it
    const first = freshProcess(keptWith(REVOCATIONS_KEY, '["refresh-earlier"]'));
    await first.restoreSession();
    await settle();
    await device().secureStoreMock.setItemAsync(REVOCATIONS_KEY, "{oops");

    await expect(first.refreshSession()).resolves.toBe("access-3");
    expect(bytes(UNPARSED_KEY)).toBe("{oops");
    expect(device().storedRevocations()).toEqual(["refresh-earlier"]);

    const next = freshProcess();
    await next.restoreSession();
    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
  });

  it.each([
    ["every one", 0],
    ["every one after its commit", 1],
  ])(
    "a sign-in whose reads of the list fail (%s) writes back every entry the app knew",
    async (_which, after) => {
      const server = await signedInAsA();
      server.logoutStatus = 503; // what the list holds stays on it
      const first = freshProcess(keptWith(REVOCATIONS_KEY, '["refresh-earlier"]'));
      await first.restoreSession();
      await settle();

      failReads(REVOCATIONS_KEY, Infinity, after);
      await signInOn(first, ACCOUNT_B);

      expect(device().storedRevocations()).toEqual(["refresh-earlier", "refresh-a1.2"]);
    },
  );

  // What this process never read is lost once it writes the list over: it reads it once more first.
  it.each([
    ["the sign-in is committed", false, true],
    ["the sign-in is committed, no token on the device before it", false, false],
    ["its next refresh writes it, the commit could not", true, true],
  ])(
    "the list can be read again just before it is written over (%s): every entry stays on it",
    async (_when, atRefresh, tokenKept) => {
      const server = await signedInAsA();
      server.dropLogouts = true; // the replaced session's revoke is not answered in this process
      const kept = keptWith(REVOCATIONS_KEY, '["refresh-earlier"]');
      if (!tokenKept) kept.delete(REFRESH_TOKEN_KEY);
      const first = freshProcess(kept);
      const readable = failReads(REVOCATIONS_KEY);
      const failOneMore = (): void => {
        readable();
        failReads(REVOCATIONS_KEY, 1);
      };
      await first.restoreSession();
      if (atRefresh) {
        const writable = failWrites(REVOCATIONS_KEY);
        await signInOn(first, ACCOUNT_B);
        await settle();
        writable();
        failOneMore();
        await first.refreshSession();
      } else {
        atNextWrite(SESSION_GENERATION_KEY, failOneMore);
        await signInOn(first, ACCOUNT_B);
      }

      expect(device().storedRevocations()).toEqual([
        "refresh-earlier",
        ...(tokenKept ? ["refresh-a1"] : []),
      ]);
    },
  );

  it("a sign-in that fails while the list cannot be read leaves its bytes as they were: a session on it stays there, and the next start ends it", async () => {
    const server = await signedInAsA();
    // Killed as the device was letting go of A: listed, not deleted yet.
    const listed = '["refresh-earlier","refresh-a1"]';
    const first = freshProcess(keptWith(REVOCATIONS_KEY, listed));
    const readable = failReads(REVOCATIONS_KEY);
    failWrites(REFRESH_TOKEN_KEY, 1);
    await first.restoreSession();
    await expect(signInOn(first, ACCOUNT_B)).rejects.toThrow("keychain busy");
    await settle();
    expect(bytes(REVOCATIONS_KEY)).toBe(listed);
    readable();
    await expect(first.refreshSession()).rejects.toMatchObject({ reason: "superseded" });
    expect(bytes(REVOCATIONS_KEY)).toBe(listed);

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(callsTo(fetchMock, REFRESH)).toEqual([]);
    expect(revoked()).toContainEqual({ refresh_token: "refresh-a1" });
    expect(server.live(user)).toBe(0);
  });
});

describe("a refresh looks at the revoke list too, not the start alone (#880 N2)", () => {
  const REFUSED = { name: "SessionExpiredError", reason: "superseded" };

  it.each([
    ["before any start (a background request)", "before"],
    ["while the start runs", "during"],
  ])(
    "a stored token the device was letting go of is not refreshed %s: nothing is sent for it, and the start ends it",
    async (_when, when) => {
      const server = await signedInAsA();
      await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-a1"]));

      const next = freshProcess();
      const starting = when === "during" ? next.restoreSession() : null;
      await expect(next.refreshSession()).rejects.toMatchObject(REFUSED);
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
      await (starting ?? next.restoreSession());
      await settle();

      expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
      expect(device().storedRefreshToken()).toBeNull();
      expect(revoked()).toEqual([{ refresh_token: "refresh-a1" }]);
      expect(server.live(user)).toBe(0);
    },
  );
});

describe("a sign-in that could not replace the stored token (#880 N3)", () => {
  /** B signs in and its token cannot be stored: `then` runs as that write fails. */
  async function failSignInB(
    session: ReturnType<typeof freshProcess>,
    then: () => void,
  ): Promise<void> {
    atNextWrite(REFRESH_TOKEN_KEY, () => {
      then();
      throw new Error("keychain busy");
    });
    await expect(signInOn(session, ACCOUNT_B)).rejects.toThrow("keychain busy");
    await settle();
  }

  /**
   * A on screen, off the list again once B's token could not be stored; but from then on the store
   * took no write of the list either, so it still names A and the removal waits.
   */
  async function removalWaiting() {
    const server = await signedInAsA();
    const session = freshProcess();
    await session.restoreSession();
    await settle();
    let writable = (): void => undefined;
    await failSignInB(session, () => {
      writable = failWrites(REVOCATIONS_KEY);
    });
    writable();
    expect(session.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(device().storedRevocations()).toEqual(["refresh-a1.2"]);
    return { server, session };
  }

  // A's old token left on the list would end A at the next start: a revoke of any token its
  // refreshes replaced ends the session.
  it.each([
    ["its next refresh writes it", false],
    ["its next refresh cannot write it either, and the one after does", true],
  ])(
    "leaves the session on screen, off the list as soon as it can be written: %s, and a start restores it",
    async (_when, stillBusy) => {
      const { server, session } = await removalWaiting();
      if (stillBusy) {
        const writable = failWrites(REVOCATIONS_KEY);
        await session.refreshSession();
        writable();
        expect(device().storedRevocations()).toEqual(["refresh-a1.2"]);
      }
      await session.refreshSession();
      expect(device().storedRevocations()).toEqual([]);

      const next = freshProcess();
      await next.restoreSession();
      await settle();
      expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
      expect(revoked()).toEqual([]);
      expect(server.live(user)).toBe(1);
    },
  );

  it("a logout of that session before its removal is written keeps it on the list: the next start revokes it", async () => {
    const { server, session } = await removalWaiting();
    server.dropLogouts = true;
    void session.logout();
    await settle();
    expect(device().storedRevocations()).toEqual(["refresh-a1.2"]);
    server.dropLogouts = false;

    await freshProcess().restoreSession();
    await settle();
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
    expect(server.live(user)).toBe(0);
  });

  it.each([
    ["the list", REVOCATIONS_KEY],
    ["the stored token", REFRESH_TOKEN_KEY],
  ])(
    "a second one, %s unreadable until its token failed too, leaves that removal waiting: the session goes on, and a start restores it",
    async (_what, key) => {
      const { server, session } = await removalWaiting();
      await failSignInB(session, failReads(key));
      await session.refreshSession();
      expect(device().storedRevocations()).toEqual([]);

      const next = freshProcess();
      await next.restoreSession();
      await settle();
      expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
      expect(revoked()).toEqual([]);
      expect(server.live(user)).toBe(1);
    },
  );

  // Nothing of that session is left on the device then: the entry its removal waits for is all
  // that can still end it. B's sign-in writes the list, with what is held merged in: one it cannot
  // read, from what was last read or written of it, and not from a write that failed.
  it.each([
    ["B's sign-in replaces it", false, false],
    ["B's sign-in replaces it, the list unreadable too,", false, true],
    ["a logout ends it, and B signs in,", true, false],
  ])(
    "before that removal is written, %s without having read its token: it stays on the list, and the next start revokes it",
    async (_what, loggingOut, listToo) => {
      const { server, session } = await removalWaiting();
      failReads(REFRESH_TOKEN_KEY, 1);
      if (listToo) failReads(REVOCATIONS_KEY);
      if (loggingOut) await session.logout();
      await signInOn(session, ACCOUNT_B);
      await settle();
      expect(device().storedRevocations()).toEqual(["refresh-a1.2"]);

      await freshProcess().restoreSession();
      await settle();
      expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
      expect(server.live(user)).toBe(0);
    },
  );

  it("does not put it on a list that could not be read: nobody let go of that session, and the next start restores it", async () => {
    const server = await signedInAsA();
    const first = freshProcess();
    const readable = failReads(REVOCATIONS_KEY);
    await first.restoreSession();
    // Readable again in time for the next step, B's revoke, which writes the list.
    await failSignInB(first, readable);

    const next = freshProcess();
    await next.restoreSession();
    await settle();
    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user });
    expect(server.live(user)).toBe(1);
  });

  it.each([
    ["on the list", 0, 0],
    ["held, the list's writes having failed", 2, 0],
    ["held, and the list cannot be read now either", 2, 2],
  ])(
    "leaves to its revoke a token the device was already letting go of: %s",
    async (_where, listWrites, listReads) => {
      await signedInAsA();
      freshProcess();
      const { refreshTokenStorage: tokens, revocationStorage: list } =
        jest.requireActual<typeof import("../tokenStorage")>("../tokenStorage");
      // A refused sign-in's token whose delete failed is still the stored one.
      failWrites(REVOCATIONS_KEY, listWrites);
      failWrites(REFRESH_TOKEN_KEY, 2); // that delete, then the write below
      await tokens.discard("refresh-a1");
      failReads(REVOCATIONS_KEY, listReads);
      await expect(
        tokens.write(
          "refresh-b2",
          () => true,
          true,
          () => undefined,
        ),
      ).rejects.toThrow("keychain busy");
      await list.settle();
      expect(device().storedRefreshToken()).toBe("refresh-a1");
      expect(device().storedRevocations()).toEqual(["refresh-a1"]);

      const next = freshProcess();
      await next.restoreSession();
      expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
      expect(callsTo(fetchMock, REFRESH)).toEqual([]);
    },
  );
});
