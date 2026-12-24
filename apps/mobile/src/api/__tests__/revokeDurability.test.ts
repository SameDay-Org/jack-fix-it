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
  callPath,
  callsTo,
  errorResponse,
  installFetchMock,
  jsonResponse,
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
  live: (account: typeof user) => number;
};

let fetchMock: FetchMock;
// The store helpers of the newest process a test started, whose store the next start finds.
let latest: typeof import("./helpers") | null = null;
let consoleWatch: ReturnType<typeof watchConsole>;
const getItem = secureStoreMock.getItemAsync.getMockImplementation();

/**
 * Two accounts. A login issues a new token of its account ("refresh-a1", "refresh-b2"); a refresh
 * rotates a live token; a logout revokes the token it names; a token that is not live gets 401.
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
    live: (account) => [...live].filter((token) => owners.get(token) === account).length,
  };
  fetchMock.mockImplementation(async (url, init) => {
    if (server.down) throw new TypeError("Network request failed");
    const path = new URL(url).pathname;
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
      live.delete(token);
    }
    return jsonResponse(204);
  });
  return server;
}

const signIn = (account: typeof user) =>
  login({ email: account.email, password: "fixture-password" });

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

beforeEach(() => {
  latest = null;
  fetchMock = installFetchMock();
  resetSecureStore();
  attachQueryClient(new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } }));
  consoleWatch = watchConsole();
});

afterEach(() => {
  if (getItem) secureStoreMock.getItemAsync.mockImplementation(getItem);
  consoleWatch.assertNoTokenLogged();
  consoleWatch.restore();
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

  it("killed inside the logout's take, its intent recorded: the start ends the logout and revokes that session once", async () => {
    const server = await signedInAsA();
    // The logout recorded its intent and put the token on the list; the app died before the delete.
    await signOutIntentStorage.record();
    await secureStoreMock.setItemAsync(REVOCATIONS_KEY, JSON.stringify(["refresh-a1"]));

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    // The start's refresh rotated A's token for the logout's tasks: the rotated one is revoked,
    // which ends A's session, and the one it replaced is not sent again.
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
    expect(server.live(user)).toBe(0);
    expect(device().storedRevocations()).toEqual([]);
  });

  it.each([429, 503])(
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

  it("a refresh answered after B replaced A, killed with the revokes in flight: the next start revokes A once, by its rotated token", async () => {
    const server = await signedInAsA();
    server.dropLogouts = true;
    let answerRefresh: () => void = () => undefined;
    const serveNow = fetchMock.getMockImplementation();
    fetchMock.mockImplementation(async (url, init) => {
      if (!serveNow) throw new Error("no server");
      const answered = await serveNow(url, init);
      if (new URL(url).pathname !== REFRESH) return answered;
      // The server rotated A's token; its answer comes back once B has replaced A.
      await new Promise<void>((resolve) => {
        answerRefresh = resolve;
      });
      return answered;
    });
    void refreshSession().catch(() => undefined);
    await settle();
    await signIn(ACCOUNT_B); // B's write puts A's "refresh-a1" on the list
    answerRefresh();
    await settle();
    // The rotated token ends A's session: the one it rotated is no longer kept for a revoke.
    expect(storedRevocations()).toEqual(["refresh-a1.2"]);
    server.dropLogouts = false;
    fetchMock.mockImplementation(serveNow); // refreshes are answered at once again

    const next = freshProcess();
    await next.restoreSession();
    await settle();

    expect(next.sessionStore.getState()).toMatchObject({ status: "signedIn", user: ACCOUNT_B });
    expect(revoked()).toEqual([{ refresh_token: "refresh-a1.2" }]);
    expect(server.live(user)).toBe(0);
    expect(device().storedRevocations()).toEqual([]);
  });

  it("the list keeps the newest 20 tokens", async () => {
    for (let n = 1; n <= 21; n += 1) await revocationStorage.add(`refresh-old-${n}`);

    expect(storedRevocations()).toEqual(
      Array.from({ length: 20 }, (_, index) => `refresh-old-${index + 2}`),
    );
  });

  it("the discard of a refused sign-in's token puts it on the list before the delete", async () => {
    seedRefreshToken("refresh-refused");
    await refreshTokenStorage.discard("refresh-refused");
    expect(storedRefreshToken()).toBeNull();
    expect(storedRevocations()).toEqual(["refresh-refused"]);
  });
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
  const UNPARSED_KEY = "jackfixit.session.pendingRevocations.unparsed";

  /** A new process's revoke list. */
  function newList() {
    freshProcess();
    return jest.requireActual<typeof import("../tokenStorage")>("../tokenStorage")
      .revocationStorage;
  }

  /** In the newest process, the next `times` reads of `key` fail (all of them when omitted). */
  function failReads(key: string, times = Infinity): void {
    const store = device().secureStoreMock;
    const read = store.getItemAsync.getMockImplementation();
    let left = times;
    store.getItemAsync.mockImplementation(async (name: string) => {
      if (name === key && left > 0) {
        left -= 1;
        throw new Error("keychain locked");
      }
      return (await read?.(name)) ?? null;
    });
  }

  const bytes = (key: string): string | null => device().snapshotSecureStore().get(key) ?? null;

  it("an add while the list cannot be read leaves its stored bytes as they were; the entry joins it at the next read", async () => {
    const list = newList();
    await list.add("fixture-previous-entry");
    const before = bytes(REVOCATIONS_KEY);
    failReads(REVOCATIONS_KEY, 2);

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

  it("a list that cannot be parsed while another is already set aside: both kept as they are; the start is signed out and keeps the session", async () => {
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
    expect(device().storedRefreshToken()).toBe("refresh-a1");
    expect(bytes(REVOCATIONS_KEY)).toBe("{oops");
    expect(bytes(UNPARSED_KEY)).toBe("[earlier");
    expect(callsTo(fetchMock, REFRESH)).toEqual([]);
    expect(revoked()).toEqual([]);
    expect(server.live(user)).toBe(1);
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
