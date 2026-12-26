import type { ApiSchema } from "@jack/shared";
import type { QueryClient } from "@tanstack/react-query";
import { useStore } from "zustand";
import { useShallow } from "zustand/react/shallow";
import { createStore } from "zustand/vanilla";

import { ApiError, LocalCleanupError, NetworkError, SessionExpiredError } from "./errors";
import { sendRequest, type PostBody } from "./http";
import {
  onboardingMarkerStorage,
  refreshTokenStorage,
  revocationStorage,
  signOutIntentStorage,
  type TakenToken,
} from "./tokenStorage";

export type SessionStatus = "restoring" | "signedOut" | "signedIn";
export type SessionUser = ApiSchema<"UserOut">;
/** Why the last restore left a stored token unused: the server could not be reached. */
export type RestoreFailure = "offline";
type AuthResponse = ApiSchema<"AuthResponse">;
type SignInPath = "/v1/auth/login" | "/v1/auth/register";

type SessionState = {
  status: SessionStatus;
  user: SessionUser | null;
  /** In memory only, never on disk. */
  accessToken: string | null;
  /** Epoch milliseconds. The token counts as expired ACCESS_TOKEN_SKEW_MS earlier. */
  accessTokenExpiresAt: number | null;
  /**
   * A sign-out could not delete the stored refresh token. The session is over in memory; restore
   * retries the delete before anything else and never signs in from that entry.
   */
  cleanupPending: boolean;
  /**
   * The last restore found a stored token but the server was unreachable (network, timeout or
   * 5xx), so the token stays for the next attempt. Set only there; cleared by a sign-in or a
   * sign-out.
   */
  restoreFailure: RestoreFailure | null;
  /**
   * The id of the account whose sign-up flow this device has not finished (#292), while that is
   * the signed-in account (or the one being restored): the gate keeps it on the flow. Set by a
   * sign-up, kept across relaunches, ended by `endOnboarding`, a sign-out or another account.
   */
  onboardingUserId: string | null;
};

const SIGNED_OUT: SessionState = {
  status: "signedOut",
  user: null,
  accessToken: null,
  accessTokenExpiresAt: null,
  cleanupPending: false,
  restoreFailure: null,
  onboardingUserId: null,
};
const RESTORING: SessionState = { ...SIGNED_OUT, status: "restoring" };

// Refresh this long before the server would reject the access token, so a request started near
// the expiry does not pay for a 401 round trip first.
const ACCESS_TOKEN_SKEW_MS = 30_000;
const MS_PER_SECOND = 1000;

export const sessionStore = createStore<SessionState>()(() => RESTORING);

/** The session as screens read it. Tokens never leave this module. */
export function useSession(): Pick<
  SessionState,
  "status" | "user" | "cleanupPending" | "restoreFailure" | "onboardingUserId"
> {
  return useStore(
    sessionStore,
    useShallow((state) => ({
      status: state.status,
      user: state.user,
      cleanupPending: state.cleanupPending,
      restoreFailure: state.restoreFailure,
      onboardingUserId: state.onboardingUserId,
    })),
  );
}

/** The session as `useSession` gives it, read once, outside React (#769). */
export function readSession(): ReturnType<typeof useSession> {
  const { status, user, cleanupPending, restoreFailure, onboardingUserId } =
    sessionStore.getState();
  return { status, user, cleanupPending, restoreFailure, onboardingUserId };
}

/**
 * Whether a session is stored on the device and not signed in (#769): a start did not restore it,
 * whatever kept it from that (no answer, a 429, an intent that cannot be read, a refusal that
 * ended nothing), so it is not known to be over. One whose sign-out could not delete its token
 * (`cleanupPending`) is over. A store that cannot be read counts as holding one. Nothing of the
 * token leaves this module.
 */
export async function keepsUnrestoredSession(): Promise<boolean> {
  const { status, cleanupPending } = sessionStore.getState();
  if (status === "signedIn" || cleanupPending) return false;
  return refreshTokenStorage.read().then(
    (token) => token !== null,
    () => true,
  );
}

let queryClient: QueryClient | null = null;

/** Lets a sign-out drop every cached server response. Called once by the root layout. */
export function attachQueryClient(client: QueryClient): void {
  queryClient = client;
}

// Session generation. Every sign-in and sign-out starts a new one. Async work notes the generation
// it started in and applies its result (storage write or delete, memory update) only while that
// generation is still current; a result from an older generation is discarded, so a refresh
// released after a logout cannot bring the session back, and an old refresh's 401 cannot clear a
// newer login. Storage writes check the generation again as they run, inside the store's queue.
let generation = 0;
const nextGeneration = (): number => ++generation;
const isCurrent = (startedIn: number): boolean => startedIn === generation;

/** The generation an authenticated operation starts in; it binds every later step to that session. */
export const sessionGeneration = (): number => generation;

/**
 * The current generation for a screen that must leave once the session its data belongs to is gone
 * (every sign-in and sign-out moves it, and each updates the session store).
 */
export const useSessionGeneration = (): number => useStore(sessionStore, () => generation);

/** Whether the session an operation started in is still the one on the device. */
export const isCurrentGeneration = (startedIn: number): boolean => isCurrent(startedIn);

// Sign-out barrier. A sign-out begins synchronously: the generation moves on, memory and the Query
// cache are cleared and the barrier goes up, all before the stored token is deleted or the server
// is told. Auth work started behind the barrier (a token lookup, a refresh, a restore) is refused
// as superseded, so nothing started during a sign-out can acquire, refresh or restore the
// departing session, and nothing it carries can be applied once the sign-out completes. A newer
// sign-in moves the generation again, which lowers the barrier for it: the old sign-out finishing
// later does not touch the new session.
let signingOut: number | null = null;
const isSigningOut = (): boolean => signingOut === generation;

// The session a logout was asked for (#752). Between the press and the sign-out, the tasks of
// `beforeSignOut` run with the session still current, and a refresh may land meanwhile: it stores
// its tokens (those tasks and the revoke need them), but no account is published for a leaving
// session, by a refresh or by `setSessionUser`, so nothing on screen moves on the way out (a gate
// the account was behind stays). Keyed by generation: the next session never inherits it.
let leavingIn: number | null = null;
const isLeaving = (startedIn: number): boolean => leavingIn === startedIn;

/**
 * A logout was asked for the session of `generation` and has not ended it yet (#757): the API
 * client sends nothing for it then, and takes no answer for it, but the logout's own cleanup.
 */
export const isLeavingGeneration = (generation: number): boolean => isLeaving(generation);

// Sign-in barrier (#773). From the moment a sign-in's answer is taken until its account is in the
// store, the device holds two accounts' credentials: the previous one's in memory, the new one's on
// its way to the stored token. A token lookup or a refresh asked then is refused as superseded, so
// a tap made in that window sends nothing, under either token, and a refresh of the previous
// session that lands then is not stored over the new token. Keyed by the generation the sign-in
// started in: a sign-out meanwhile moves the generation, which lowers it for the next session.
// The invariant: no instant has the new account's token readable with the previous account's
// generation current, even when forgetting the previous account's data throws (then the device
// signs out in the same step, `abandonSignIn`).
let applyingSignIn: number | null = null;
const isApplyingSignIn = (): boolean => applyingSignIn === generation;
// Settles once the sign-in being applied has ended and its session is decided (#804): a token
// lookup the barrier refuses is answered then, so its caller sees whether its session was replaced.
let signInEnded: Promise<void> = Promise.resolve();

// A session that lost what is behind it while a sign-in was being applied over it (#804): that
// sign-in's write replaced its stored token, or a refresh of it answered then and was not stored
// (the stored token is rotated out, and the answer is revoked). Set only while that sign-in is
// applied, read as it ends: if it failed, the session is still the one on the device, with nothing
// a refresh could use. Keyed by generation, like the barrier.
let lostIn: number | null = null;

/** Refuses auth work started while the current session is signing out, or being replaced. */
function ensureSessionSettled(): void {
  if (isSigningOut() || isApplyingSignIn()) throw new SessionExpiredError("superseded");
}

// What features keep of a session outside the Query cache (a sent request's confirmation, a
// request draft), forgotten with the cache.
const sessionDataForgetters = new Set<() => void>();

/**
 * Registers `forget` for data a feature keeps of the signed-in account outside the Query cache. It
 * runs with the cache clear at the start of every sign-out, and when a sign-in brings another
 * account. Returns the unregister.
 */
export function onSignOut(forget: () => void): () => void {
  sessionDataForgetters.add(forget);
  return () => {
    sessionDataForgetters.delete(forget);
  };
}

/**
 * Clears the Query cache and runs every forgetter, each even when one before it throws: one
 * failing feature does not keep the others' data. Throws the first failure once all have run.
 */
function forgetSessionData(): void {
  const failures: unknown[] = [];
  const attempt = (forget: () => void): void => {
    try {
      forget();
    } catch (error) {
      failures.push(error);
    }
  };
  attempt(() => queryClient?.clear());
  for (const forget of sessionDataForgetters) attempt(forget);
  if (failures.length > 0) throw failures[0];
}

/** A forgetter's failure, kept to be thrown once the sign-out has ended the session. */
type Unforgotten = { error: unknown } | null;

/**
 * Starts a sign-out: new generation, barrier up, memory and cache cleared. Synchronous on purpose.
 * Never throws: a forgetter that fails does not keep the session (#804, #799 review). Its failure
 * comes back, for the caller to throw once the token is off the device and revoked.
 */
function beginSignOut(): { startedIn: number; unforgotten: Unforgotten } {
  const startedIn = nextGeneration();
  signingOut = startedIn;
  sessionStore.setState((state) => ({ ...SIGNED_OUT, cleanupPending: state.cleanupPending }));
  try {
    forgetSessionData();
    return { startedIn, unforgotten: null };
  } catch (error) {
    return { startedIn, unforgotten: { error } };
  }
}

/**
 * Takes the stored token off the device, queued ahead of any storage work started later, and
 * records a failed delete as `cleanupPending` while the sign-out of `startedIn` is current. The
 * onboarding marker goes with it: a later sign-in is never forced back into the flow. So does a
 * sign-out intent, once the token is gone: nothing is left for a start to finish (#768).
 */
async function forgetStoredToken(startedIn: number): Promise<TakenToken> {
  const taken = await refreshTokenStorage.take();
  await onboardingMarkerStorage.clear();
  if (taken.deleted) await signOutIntentStorage.clear();
  if (isCurrent(startedIn)) sessionStore.setState({ cleanupPending: !taken.deleted });
  return taken;
}

/** Lowers the barrier of the sign-out of `startedIn`; a newer sign-out keeps its own. */
function endSignOut(startedIn: number): void {
  if (signingOut === startedIn) signingOut = null;
}

/**
 * A sign-in stored its token, and the previous account's data could not all be forgotten (#773).
 * Neither account can be kept: the previous one's stored token is already replaced and part of its
 * data is gone, and the new one would be shown over what a failing feature still holds. So the
 * device signs out. Called in the same synchronous step as the failure: the previous session ends
 * at once (every request or key pinned to it is refused) and a sign-out barrier goes up, so the
 * new token is never readable under the previous generation. Then the new token is taken off the
 * device and its server session revoked; a failed delete is kept as `cleanupPending`.
 */
async function abandonSignIn(refreshToken: string): Promise<void> {
  const startedIn = nextGeneration();
  signingOut = startedIn;
  sessionStore.setState((state) => ({ ...SIGNED_OUT, cleanupPending: state.cleanupPending }));
  try {
    await forgetStoredToken(startedIn);
    await revokeRemote(refreshToken);
  } finally {
    endSignOut(startedIn);
  }
}

/**
 * Stores the pair for the session of `startedIn`; resolves to false when that session is gone.
 * A `signIn` stores a new session (`refreshTokenStorage.write`). With `onboarding`, the account
 * enters its sign-up flow in the same update that signs it in, so no render sees it signed in and
 * off the flow. Otherwise the marker follows the account: the one being restored (or signing in
 * again) keeps its own, and another account ends it. `replaced`: as `refreshTokenStorage.write`.
 */
async function applyAuth(
  auth: AuthResponse,
  startedIn: number,
  {
    signIn = false,
    onboarding = false,
    replaced,
  }: { signIn?: boolean; onboarding?: boolean; replaced?: (token: string | null) => void } = {},
): Promise<boolean> {
  // A refresh is not stored while a sign-in replaces its session; the sign-in's own write is. Its
  // answer rotated the stored token out, so the session has nothing left behind it (#804). Nor
  // once a sign-in's write replaced that token and the sign-in failed: no account was on screen
  // to sign out (a start that kept the token), and its late answer would show it (#854 review).
  const wanted = (): boolean => {
    if (!isCurrent(startedIn)) return false;
    if (signIn) return true;
    if (applyingSignIn === startedIn) lostIn = startedIn;
    return lostIn !== startedIn;
  };
  let written: boolean;
  try {
    written = await refreshTokenStorage.write(auth.refresh_token, wanted, signIn, replaced);
  } catch (error) {
    // A store that cannot take a sign-in's session (its token's or its generation's write failed,
    // #768) keeps none of it: the server session is revoked too.
    if (signIn) await revokeRemote(auth.refresh_token);
    throw error;
  }
  if (!written || !wanted()) return false;
  const previous = sessionStore.getState();
  // Another account's data goes first, while a sign-in's barrier still refuses token lookups: a
  // forgetter that asked for one would get nothing (#773). When forgetting fails, the device signs
  // out before the barrier can drop: the previous generation never pairs with the new token.
  if (previous.user && previous.user.id !== auth.user.id) {
    try {
      forgetSessionData();
    } catch (error) {
      await abandonSignIn(auth.refresh_token);
      throw error;
    }
  }
  // A sign-in's session begins here, in the same step that puts its account in the store (#773):
  // no instant has the new generation with the previous account's token in memory, so a tap is
  // pinned to the account on screen.
  const appliedIn = signIn ? nextGeneration() : startedIn;
  // A logout was asked for this session: its tokens are kept, and the screen stays as it was:
  // the same account, or no session at all while a start ends a logout it lost (#768).
  const unchanged =
    isLeaving(appliedIn) && (previous.status !== "signedIn" || previous.user?.id === auth.user.id);
  const onboardingUserId =
    onboarding || previous.onboardingUserId === auth.user.id ? auth.user.id : null;
  sessionStore.setState({
    status: unchanged ? previous.status : "signedIn",
    user: unchanged ? previous.user : auth.user,
    accessToken: auth.access_token,
    accessTokenExpiresAt: Date.now() + auth.expires_in * MS_PER_SECOND,
    cleanupPending: false,
    restoreFailure: null,
    onboardingUserId,
  });
  if (onboarding) {
    // Best effort, behind the token in the store's queue: without it the flow does not resume
    // after a relaunch, and nothing else is lost.
    void onboardingMarkerStorage
      .write(auth.user.id, () => isCurrent(appliedIn))
      .catch(() => undefined);
  } else if (previous.onboardingUserId !== null && onboardingUserId === null) {
    void onboardingMarkerStorage.clear();
  }
  return true;
}

/**
 * Asks the server to revoke a token family. Best effort: the device forgets it either way. Durable
 * (#804): the token is on the revoke list until the server answers for good, so a revoke that fails
 * or is cut off by a kill is sent again by the next start. A token the device let go of is on the
 * list already (taken, discarded or overwritten in the same step); one it never stored is put there
 * in the store's queue, while the request goes out at once: a revoke never waits for storage work
 * ahead of it, and its removal is queued after its add.
 */
async function revokeRemote(refreshToken: string): Promise<void> {
  void revocationStorage.add(refreshToken);
  await sendRevoke(refreshToken);
}

// The server refused a revoke for its rate limit (#880): this process sends no more of the revoke
// list, whichever revoke got that answer. The rest would be refused too, or would use up the next
// window, which the person's own logout may need. Never lowered: the list goes on in the app's next
// process, not at a second restore in this one.
let revokesLimited = false;

// The revokes this process has in flight, and the tokens the server answered for good (#906). Every
// restore goes over the revoke list on its own, and one that comes while another is still sending it
// ("Try again" on the offline screen) finds the same entries.
const revokesInFlight = new Set<{ token: string; ended: Promise<void> }>();
const revokesAnswered = new Set<string>();

/**
 * `requestRevoke`, kept in `revokesInFlight` until it ends. Only the revoke list's loop looks there
 * (#906): a logout, a sign-in or a refused refresh does not wait for one in flight. Never rejects.
 */
async function sendRevoke(refreshToken: string): Promise<void> {
  const revoke = { token: refreshToken, ended: requestRevoke(refreshToken) };
  revokesInFlight.add(revoke);
  await revoke.ended;
  revokesInFlight.delete(revoke);
}

/**
 * One revoke, of a token already put on the revoke list. If the list could not take it then, it is
 * tried again as the request leaves, and again when no final answer came (#880): listing the token
 * again could undo its removal. It leaves the list once the server answered for good, in the
 * store's queue: the answer is not held behind storage work either. Never rejects.
 */
async function requestRevoke(refreshToken: string): Promise<void> {
  void revocationStorage.settle();
  try {
    await sendRequest<undefined>("POST", "/v1/auth/logout", {
      body: { refresh_token: refreshToken },
    });
  } catch (error) {
    // The API answers 204 whatever the token's state, or refuses the body for good. Any other
    // answer, or none, does not say the session is over (a 401, 403 or 404 comes from something in
    // front of the API): the token stays for the next start (#880).
    const status = error instanceof ApiError ? error.status : null;
    if (status === TOO_MANY_REQUESTS) revokesLimited = true;
    if (status === null || !REVOKE_REFUSED.has(status)) {
      void revocationStorage.settle();
      return;
    }
  }
  revokesAnswered.add(refreshToken);
  void revocationStorage.remove(refreshToken);
}

/**
 * Revokes the session of `startedIn` whose token a sign-in's write replaced (#804). One that is
 * leaving is revoked once its logout's tasks have run: they go out under it (the push token's
 * removal), and the server refuses a revoked session's bearer (#161). Its token is on the revoke
 * list from the overwrite on, so a kill before then leaves it to the next start. It is not listed
 * again here: a refused refresh may have put its successor there meanwhile (#880). Never rejects.
 */
async function revokeReplaced(token: string, startedIn: number): Promise<void> {
  if (isLeaving(startedIn) && tasksInFlight?.generation === startedIn) {
    await tasksInFlight.promise;
  }
  await sendRevoke(token);
}

/**
 * Sends what the revoke list holds, one at a time: what a previous process left there (#804), and
 * what this start let go of without a final answer. Stops once the server refuses a revoke of this
 * process for its rate limit, one of these or any other (`revokesLimited`, #880): what is on the
 * list then stays there for the next process. A token with a revoke in flight comes last, once
 * that has ended, and one the server answered for good is left out (#906). Never rejects.
 */
async function revokeLeftBehind(): Promise<void> {
  const left = new Set(await revocationStorage.read());
  while (left.size > 0 && !revokesLimited) {
    const inFlight = [...revokesInFlight];
    const token = [...left].find((entry) => !inFlight.some((revoke) => revoke.token === entry));
    if (token === undefined) {
      // Each one left has a revoke in flight: the first to end may need another try.
      await Promise.race(inFlight.map((revoke) => revoke.ended));
    } else {
      left.delete(token);
      if (!revokesAnswered.has(token)) await sendRevoke(token);
    }
  }
}

async function signIn<P extends SignInPath>(
  path: P,
  body: PostBody<P>,
  onboarding = false,
): Promise<void> {
  const startedIn = generation;
  const auth = await sendRequest<AuthResponse>("POST", path, { body });
  // A sign-out or another sign-in won while the request was in flight, or another sign-in's answer
  // is being applied (the first answer wins): the new server session is not ours to keep.
  if (!isCurrent(startedIn) || applyingSignIn === startedIn) {
    await revokeRemote(auth.refresh_token);
    throw new SessionExpiredError("superseded");
  }
  applyingSignIn = startedIn;
  let endSignIn: () => void = () => undefined;
  signInEnded = new Promise<void>((resolve) => {
    endSignIn = resolve;
  });
  const previous: { token?: string } = {};
  let applied: boolean;
  try {
    applied = await applyAuth(auth, startedIn, {
      signIn: true,
      onboarding,
      // A token the write overwrote, or one it could not read (null): either way the session
      // on screen has no token left behind it.
      replaced: (token) => {
        if (token !== null) previous.token = token;
        lostIn = startedIn;
      },
    });
  } finally {
    if (applyingSignIn === startedIn) applyingSignIn = null;
    // The session whose token this sign-in's write replaced has no copy left on the device (#804):
    // its server session goes too, best effort and without holding the sign-in back, and if this
    // sign-in failed and left it on screen, the device signs out.
    if (previous.token) void revokeReplaced(previous.token, startedIn);
    await endIfLost(startedIn).finally(endSignIn);
  }
  if (!applied) {
    // Refused once stored (a sign-out began meanwhile): its token is off the device before the
    // refusal is answered (#804), so no start after it restores the session refused here.
    await refreshTokenStorage.discard(auth.refresh_token);
    await revokeRemote(auth.refresh_token);
    throw new SessionExpiredError("superseded");
  }
  // A login never starts a sign-up flow: a marker that a failed delete left on the device goes
  // now, before a relaunch could read it. The account this device is signing up keeps its own
  // (`applyAuth` kept it on its flow): it left the flow for Welcome and logged in again (#292).
  if (!onboarding && sessionStore.getState().onboardingUserId === null) {
    void onboardingMarkerStorage.clear();
  }
}

/**
 * Replaces the signed-in user with a fresher copy from the server (after a phone verification).
 * Applied only to the same account while it is still signed in: a response that lands after a
 * sign-out or another sign-in is dropped, and so is one that lands once a logout was asked for
 * the session (#752).
 */
export function setSessionUser(user: SessionUser): void {
  const state = sessionStore.getState();
  if (state.status !== "signedIn" || state.user?.id !== user.id || isLeaving(generation)) return;
  sessionStore.setState({ user });
}

export type RegisterOptions = {
  /**
   * The new account enters the sign-up flow (#292): the gate keeps it on the flow, on this device
   * and across relaunches, until `endOnboarding`.
   */
  onboarding?: boolean;
};

export function register(
  body: PostBody<"/v1/auth/register">,
  options: RegisterOptions = {},
): Promise<void> {
  return signIn("/v1/auth/register", body, options.onboarding ?? false);
}

/**
 * The signed-in account finished its sign-up flow: the gate shows the app from the next update,
 * and the device forgets the marker. Memory first, so the screen moves on even if the delete
 * fails; a marker left on disk is cleared again when the finished flow is next restored.
 */
export async function endOnboarding(): Promise<void> {
  sessionStore.setState({ onboardingUserId: null });
  await onboardingMarkerStorage.clear();
}

export function login(body: PostBody<"/v1/auth/login">): Promise<void> {
  return signIn("/v1/auth/login", body);
}

// Work a feature must finish with the departing session's credentials, before a person's logout
// clears them (the push token's removal, #334).
type SignOutTask = { run: (account: SessionUser | null) => Promise<void>; timeoutMs: number };
const signOutTasks = new Set<SignOutTask>();
let tasksInFlight: { generation: number; promise: Promise<void> } | null = null;

/**
 * Registers `run` for every logout of a signed-in session: it runs before anything is cleared,
 * while the session can still call the API (each call pinned to it), and the logout waits for it
 * at most `timeoutMs`. Best effort: a failure or a timeout never stops the sign-out, and a session
 * the server ended (an expired refresh) has no credentials left to run it with. `run` gets the
 * account that is signing out, or null when none is on screen: a start ending a logout it lost
 * (#768). Returns the unregister.
 */
export function beforeSignOut(
  run: (account: SessionUser | null) => Promise<void>,
  options: { timeoutMs: number },
): () => void {
  const task: SignOutTask = { run, timeoutMs: options.timeoutMs };
  signOutTasks.add(task);
  return () => {
    signOutTasks.delete(task);
  };
}

/** Settles when `task` does or after its `timeoutMs`, whichever comes first; never rejects. */
function runBounded(task: SignOutTask, account: SessionUser | null): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, task.timeoutMs);
    Promise.resolve()
      .then(() => task.run(account))
      .catch(() => undefined)
      .finally(() => {
        clearTimeout(timer);
        resolve();
      });
  });
}

/**
 * The tasks of a logout, or null when there is nothing to wait for (no task, or no session
 * credentials to run them with). A second logout while they run waits for the same ones. A start
 * ending a lost logout (#768) has the credentials and no signed-in screen.
 */
function runSignOutTasks(): Promise<void> | null {
  const { accessToken, user: account } = sessionStore.getState();
  if (signOutTasks.size === 0 || accessToken === null) return null;
  if (tasksInFlight?.generation === generation) return tasksInFlight.promise;
  const tasks = [...signOutTasks].map((task) => runBounded(task, account));
  const promise = Promise.all(tasks).then(() => {
    if (tasksInFlight?.promise === promise) tasksInFlight = null;
  });
  tasksInFlight = { generation, promise };
  return promise;
}

/**
 * Ends the session. What `beforeSignOut` registered runs first, while the session is still signed
 * in (each task bounded; with none, nothing is awaited). Then memory, the Query cache and what
 * `onSignOut` registered are cleared before the next await; the stored token is deleted and
 * revoked on the server (best effort), with the barrier up until the revoke settles. Rejects with
 * `LocalCleanupError` when the stored token could not be deleted; `cleanupPending` is set in that
 * case. A sign-in that completes meanwhile owns the session and is left alone. From the call on,
 * the session publishes no account (`leavingIn`): what lands while the tasks run changes nothing
 * on screen.
 */
export function logout(): Promise<void> {
  const startedIn = generation;
  leavingIn = startedIn;
  // On the device first, queued ahead of the tasks' storage work (#768): if the app is killed
  // before the session ends, the next start ends it (`finishLostLogout`). Bound to this session,
  // asked now: a sign-in whose write is ahead in the queue and stores a new session first has
  // taken the device, and that session is not this logout's to end (#798 review).
  void signOutIntentStorage.record();
  return leave(startedIn);
}

/** The logout of the session of `startedIn`: the `beforeSignOut` tasks, then the sign-out. */
function leave(startedIn: number): Promise<void> {
  const tasks = runSignOutTasks();
  if (!tasks) return endSession();
  // The session may have ended meanwhile (the server rejected a refresh) and another signed in:
  // that one is not this logout's to end.
  return tasks.then(() => (isCurrent(startedIn) ? endSession() : undefined));
}

async function endSession(): Promise<void> {
  const { startedIn, unforgotten } = beginSignOut();
  try {
    const { token, deleted } = await forgetStoredToken(startedIn);
    // Put on the revoke list as it was taken: not listed again, as in `revokeReplaced` (#880).
    if (token) await sendRevoke(token);
    if (!deleted && isCurrent(startedIn)) throw new LocalCleanupError();
  } finally {
    endSignOut(startedIn);
  }
  if (unforgotten) throw unforgotten.error;
}

/** The server rejected the session of `startedIn`: forget it, unless a newer one replaced it. */
async function signOutIfCurrent(startedIn: number): Promise<void> {
  if (!isCurrent(startedIn)) return;
  const { startedIn: signingOutIn, unforgotten } = beginSignOut();
  try {
    await forgetStoredToken(signingOutIn);
  } finally {
    endSignOut(signingOutIn);
  }
  if (unforgotten) throw unforgotten.error;
}

/**
 * As a sign-in over the session of `startedIn` ends: signs that session out if it is still on
 * screen with nothing behind it (`lostIn`, #804), so its account is not shown until its next
 * refresh fails. One that is leaving is left to its logout, which ends it with its cleanup done.
 */
async function endIfLost(startedIn: number): Promise<void> {
  if (lostIn !== startedIn || isLeaving(startedIn)) return;
  if (sessionStore.getState().status !== "signedIn") return;
  await signOutIfCurrent(startedIn);
}

type RefreshInFlight = { generation: number; promise: Promise<string> };
let refreshInFlight: RefreshInFlight | null = null;

/**
 * Rotates the refresh token and resolves to the new access token. One refresh at a time per
 * session: every caller that needs one while it runs awaits the same promise, because two
 * refreshes with the same token make the server revoke the whole family. Refused during a
 * sign-out, since it would read the departing token, and while a sign-in is being applied (#773),
 * since the stored token is then the next account's.
 */
export async function refreshSession(): Promise<string> {
  ensureSessionSettled();
  const inFlight =
    refreshInFlight?.generation === generation ? refreshInFlight : startRefresh(generation);
  return inFlight.promise;
}

function startRefresh(startedIn: number): RefreshInFlight {
  const promise = rotateRefreshToken(startedIn).finally(() => {
    if (refreshInFlight?.promise === promise) refreshInFlight = null;
  });
  refreshInFlight = { generation: startedIn, promise };
  return refreshInFlight;
}

async function rotateRefreshToken(startedIn: number): Promise<string> {
  if (sessionStore.getState().cleanupPending) throw new SessionExpiredError();
  const [intent, refreshToken, revoking] = await Promise.all([
    signOutIntentStorage.read(),
    refreshTokenStorage.read(),
    revocationStorage.read(),
  ]);
  if (!isCurrent(startedIn)) throw new SessionExpiredError("superseded");
  // A logout of the stored session is still to finish (#768): only that logout refreshes it. A
  // start that has not checked the intent yet, or a background one (a location fix), gets nothing.
  // An intent that cannot be read counts as one, as it does for the restore. So does a revoke
  // list that cannot be read: the token may be on it (#876). One that is on it is being let go of:
  // it is the start's to end (#880).
  const lettingGo = revoking === null || (refreshToken !== null && revoking.includes(refreshToken));
  if ((intent !== "none" || lettingGo) && !isLeaving(startedIn)) {
    throw new SessionExpiredError("superseded");
  }
  if (!refreshToken) {
    await signOutIfCurrent(startedIn);
    throw new SessionExpiredError();
  }

  let auth: AuthResponse;
  try {
    auth = await sendRequest<AuthResponse>("POST", "/v1/auth/refresh", {
      body: { refresh_token: refreshToken },
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      try {
        await signOutIfCurrent(startedIn);
      } finally {
        // The server refused the token: its session is over, there is nothing to revoke (#804).
        await revocationStorage.remove(refreshToken);
      }
      throw new SessionExpiredError();
    }
    // A network failure, a timeout or a 5xx: the session and the stored token stay.
    throw error;
  }

  if (!(await applyAuth(auth, startedIn))) {
    // The successor's revoke ends the session: it goes on the revoke list for both (#804, #880).
    void refreshTokenStorage.retire(refreshToken, auth.refresh_token);
    await sendRevoke(auth.refresh_token);
    throw new SessionExpiredError("superseded");
  }
  // The list names the token this one replaced, or may, and a logout is ending the session: the new
  // token takes its place there before that logout takes it off the device (#804, #880).
  if (lettingGo) void refreshTokenStorage.retire(refreshToken, auth.refresh_token);
  return auth.access_token;
}

/**
 * A usable access token: the one in memory while it is fresh, otherwise a refreshed one. Refused
 * during a sign-out, so a request started then never carries the departing credentials, and while
 * a sign-in is being applied (#773), so a tap made then is sent under neither account's token.
 * That refusal is answered once the sign-in has ended (#804): its caller then sees whether its
 * session was replaced, and a save the replaced session left behind ends silently instead of
 * showing its failure to the next account.
 */
export async function getAccessToken(): Promise<string> {
  if (isApplyingSignIn()) {
    await signInEnded;
    throw new SessionExpiredError("superseded");
  }
  ensureSessionSettled();
  const { accessToken, accessTokenExpiresAt } = sessionStore.getState();
  const fresh =
    accessToken !== null &&
    accessTokenExpiresAt !== null &&
    Date.now() < accessTokenExpiresAt - ACCESS_TOKEN_SKEW_MS;
  return fresh ? accessToken : refreshSession();
}

/** Finishes a sign-out whose delete failed earlier. The entry is deleted, never signed in from. */
async function retryCleanup(startedIn: number): Promise<void> {
  const deleted = await refreshTokenStorage.clear().then(
    () => true,
    () => false,
  );
  await onboardingMarkerStorage.clear();
  if (deleted) await signOutIntentStorage.clear();
  if (isCurrent(startedIn)) sessionStore.setState({ ...SIGNED_OUT, cleanupPending: !deleted });
}

/**
 * Ends the session a logout was asked for when the app was killed before the logout ended it
 * (#768), before anything is shown. Its credentials come back without publishing it (`leavingIn`:
 * the status stays "restoring", so the gate keeps the launch frame), the logout's tasks run with
 * them (the push token's removal), and the session ends as a logout ends it: token deleted,
 * revoked with what is stored, intent cleared. Without credentials (offline, or the server ended
 * the session) the tasks are skipped and the device still forgets the session, as a logout does.
 * `stored`: the token the start found; with none there is nothing to refresh. The token its refresh
 * stores takes its place on the revoke list too, if it is there or may be (#804): the logout takes
 * and revokes the new one, which ends the same session, and a kill before then leaves it and the
 * intent for the next start.
 */
async function finishLostLogout(startedIn: number, stored: string | null): Promise<void> {
  leavingIn = startedIn;
  if (stored !== null) await refreshSession().catch(() => undefined);
  // The server rejected the session: that sign-out already took the token and the intent.
  if (!isCurrent(startedIn)) return;
  // A failed delete is already recorded (`cleanupPending`); the intent stays for the next start.
  await leave(startedIn).catch(() => undefined);
}

/**
 * Rebuilds the session from the stored refresh token on app start. With no token the user is
 * signed out. When the server cannot be reached, the token stays on disk for the next attempt and
 * the app routes as signed out meanwhile. A pending cleanup is finished first, never signed in from,
 * and so is a logout the app was killed in the middle of (#768). An intent that cannot be read
 * routes as signed out and deletes nothing: the next start reads it again. During a sign-out
 * there is nothing to restore: memory already says signed out and the stored token is on its way
 * out, so it is not read. Once the session is settled, the revokes a previous process left
 * unanswered are sent, without holding the start back (#804).
 */
export async function restoreSession(): Promise<void> {
  try {
    await restore();
  } finally {
    void revokeLeftBehind();
  }
}

async function restore(): Promise<void> {
  if (isSigningOut()) return;
  const startedIn = generation;
  if (sessionStore.getState().cleanupPending) {
    await retryCleanup(startedIn);
    return;
  }
  const [intent, refreshToken, revoking] = await Promise.all([
    signOutIntentStorage.read(),
    refreshTokenStorage.read().catch(() => null),
    revocationStorage.read(),
  ]);
  if (!isCurrent(startedIn)) return;
  if (intent === "pending") {
    await finishLostLogout(startedIn, refreshToken);
    return;
  }
  if (intent === "unreadable") {
    sessionStore.setState(SIGNED_OUT);
    return;
  }
  if (!refreshToken) {
    sessionStore.setState(SIGNED_OUT);
    return;
  }
  // The revoke list cannot be read: whether the device was letting go of this token is unknown
  // (#876). As for an intent that cannot be read: signed out, nothing deleted, the next start reads
  // again.
  if (revoking === null) {
    sessionStore.setState(SIGNED_OUT);
    return;
  }
  // The device was letting go of this token when the app was killed (#804): it is on the revoke
  // list, never signed in from. The delete is finished now; the revoke goes with the list.
  if (revoking.includes(refreshToken)) {
    await retryCleanup(startedIn);
    return;
  }
  // Known before the session can be signed in, so the gate's first signed-in render already
  // holds the account on its flow (no app screen in between).
  const onboardingUserId = await onboardingMarkerStorage.read();
  if (!isCurrent(startedIn)) return;
  sessionStore.setState({ onboardingUserId });
  try {
    await refreshSession();
  } catch (error) {
    // A sign-out or a sign-in took over: the session is theirs.
    if (!isCurrent(startedIn)) return;
    // Refused with nothing ended: the refresh could not read the intent (#768). As when the start
    // cannot: signed out, nothing deleted, and the next start reads again.
    if (error instanceof SessionExpiredError) {
      sessionStore.setState(SIGNED_OUT);
      return;
    }
    sessionStore.setState({
      ...SIGNED_OUT,
      restoreFailure: isServerUnreachable(error) ? "offline" : null,
    });
  }
}

const SERVER_ERROR_MIN_STATUS = 500;
const TOO_MANY_REQUESTS = 429;
/** How the API refuses a revoke's body: sent again, it gets the same answer. */
const REVOKE_REFUSED: ReadonlySet<number> = new Set([400, 422]);

/** No answer, a timeout or a server failure: the session may well be valid, the device just cannot tell. */
function isServerUnreachable(error: unknown): boolean {
  return (
    error instanceof NetworkError ||
    (error instanceof ApiError && error.status >= SERVER_ERROR_MIN_STATUS)
  );
}
