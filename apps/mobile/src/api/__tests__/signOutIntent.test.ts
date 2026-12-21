import { QueryClient } from "@tanstack/react-query";

import { apiDelete, apiGet } from "../client";
import {
  attachQueryClient,
  beforeSignOut,
  login,
  logout,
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
  resetSecureStore,
  secureStoreMock,
  seedRefreshToken,
  seedSignOutIntent,
  settle,
  SIGN_OUT_INTENT_KEY,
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

  it("a sign-in that cannot delete a leftover intent keeps nothing, and the logout still ends at the next start", async () => {
    seedRefreshToken("refresh-1");
    seedSignOutIntent("gen-1"); // an earlier start could not read it, so it is still pending
    serve();
    const deleteItem = secureStoreMock.deleteItemAsync.getMockImplementation();
    secureStoreMock.deleteItemAsync.mockImplementation(async (key: string) => {
      if (key === SIGN_OUT_INTENT_KEY) throw new Error("keychain busy");
      await deleteItem?.(key);
    });
    try {
      await expect(login({ email: user.email, password: "correct horse battery" })).rejects.toThrow(
        "keychain busy",
      );
    } finally {
      if (deleteItem) secureStoreMock.deleteItemAsync.mockImplementation(deleteItem);
    }
    // The new server session is revoked, and nothing of it is on the device or on screen.
    expect(callBody(callsTo(fetchMock, LOGOUT)[0])).toEqual({ refresh_token: "refresh-5" });
    expect(storedRefreshToken()).toBe("refresh-1");
    expect(storedSignOutIntent()).toBe("gen-1");
    expect(seen.map(({ status }) => status)).not.toContain("signedIn");

    newStart();
    await restoreSession();

    expect(paths()).toEqual(["/v1/auth/login", LOGOUT, REFRESH, DEVICES, LOGOUT]);
    expect(storedRefreshToken()).toBeNull();
    expect(storedSignOutIntent()).toBeNull();
    expect(sessionStore.getState()).toEqual(SIGNED_OUT);
  });
});
