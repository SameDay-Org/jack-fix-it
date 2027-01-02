/**
 * The admin panel session (D16.1, #80): the API's tokens in httpOnly cookies, staff only.
 *
 * - `jfi_at` (access) and `jfi_rt` (refresh) are httpOnly, SameSite=Strict, Path=/admin and
 *   Secure when deployed. Client JavaScript never sees them; they never go in a URL or a log.
 * - `requireStaff()` (the panel layout) checks the session on every request against
 *   `GET /v1/auth/me`, so a role change or a suspension takes effect at once.
 * - Only a server action or a route handler may write cookies, so a server component that
 *   finds an expired access token redirects to `/admin/session/refresh`, which refreshes once
 *   (rotating both cookies) and comes back; any failure ends at `/admin/session/end`, which
 *   clears the cookies and goes to the login. Except a refresh the API cannot answer just now
 *   (429, 503, no answer in time): the cookies stay and `/admin/session/busy` says so (#530).
 * - The auth calls (login, refresh, logout, the password's change) carry the web service's key
 *   and the visitor's address (`visitorForwarding`), so the API's per-address limits count each
 *   visitor and not this server (#530).
 * - Each login gets a random session id. `jfi_sid` holds `<sid>.<user id>` and only login
 *   sets it (and the change of a temporary password, whose answer is a new session, #857); the
 *   token cookies hold `<sid>.<token>`, and a refresh writes the new tokens under the same sid,
 *   never the marker. Tokens count only under the current login's sid (compared
 *   in constant time), and `/me` must answer the login's user. So a refresh response that
 *   lands late (another tab, a slow network) cannot revive a logout, nor put user A's tokens
 *   under user B's later login: the next render ends the session. The API only ever sees the
 *   raw tokens.
 * - `jfi_reader` is the one cookie of a session that a script can read (#1017): a random value of
 *   its own, set and cleared with the session, so that a tab can tell that the session is another
 *   one. No check of a session looks at it, and the API never gets it.
 * - Both session routes act only on requests from this site (`fromThisSite`): a cross-site
 *   navigation arrives without the Strict cookies, and a Set-Cookie on it would still delete
 *   them in the browser.
 * - A server action never leaves through the session routes (`staffActionAuth`): Next follows
 *   an action's redirect itself, on the server, and drops that inner response's Set-Cookie, so
 *   the refresh route would rotate the refresh token at the API while the browser kept the old
 *   cookies. An action may write cookies, so it renews or ends the session in place.
 * - An account whose password is still the temporary one an admin typed (#856: `/me` says
 *   `password_change_required`, and the API refuses it every staff route) opens one page only,
 *   the change of that password (#857). `requireStaff()` and `staffActionAuth()` send it there,
 *   so no page, route handler or action checks it by itself; that page's own checks
 *   (`requirePasswordChange()`, `passwordChangeAuth()`) send every other account to the panel.
 */
import { randomBytes, timingSafeEqual } from "node:crypto";

import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import type { NextRequest } from "next/server";
import { cache } from "react";

import type { components } from "@jack/shared";

import { ApiError, apiGet, apiPost } from "./api";
import { forwardingHeaders } from "./public-form/visitor";
import { READER_COOKIE } from "./reader";
import { PATH_HEADER, RETURN_PARAM, safeReturnPath, withReturn } from "./return-path";

export type User = components["schemas"]["UserOut"];
export type AuthResponse = components["schemas"]["AuthResponse"];

export const ACCESS_COOKIE = "jfi_at";
export const REFRESH_COOKIE = "jfi_rt";
// Set by a refresh for a little less than the new access token lives: if the API still refuses
// that token, the session ends instead of refreshing again, so a broken session never loops,
// while a refresh that becomes due later, once the token expires, still happens.
export const REFRESHED_COOKIE = "jfi_rf";
export const SESSION_COOKIE = "jfi_sid";
const SESSION_COOKIES = [ACCESS_COOKIE, REFRESH_COOKIE, REFRESHED_COOKIE, SESSION_COOKIE];
/** The whole site: a script sees it whichever page the tab was loaded at. */
const READER_COOKIE_PATH = "/";
export const PANEL_PATH = "/admin";
export const LOGIN_PATH = "/admin/login";
/** Where an account with a temporary password chooses its own (#857). */
export const CHANGE_PATH = "/admin/change-password";
export const REFRESH_PATH = "/admin/session/refresh";
export const END_PATH = "/admin/session/end";
/** Where the panel waits when the API could not renew the session just now (#530). */
export const BUSY_PATH = "/admin/session/busy";
/** The busy page's wait before its one retry (`?wait=`), and the refresh route's mark on it. */
export const WAIT_PARAM = "wait";
export const RETRIED_PARAM = "retried";
/** The sign-in's mark (`?ended=1`) after a change of password that found its session over (#887). */
export const ENDED_PARAM = "ended";
/** The longest API wait (Retry-After, seconds) the busy page retries after by itself (#530). */
export const BUSY_AUTO_RETRY_MAX_SECONDS = 5;
const STAFF_ROLES: ReadonlySet<string> = new Set(["agent", "admin"]);
const DEPLOYED: ReadonlySet<string> = new Set(["staging", "production"]);

export type CookieOptions = {
  httpOnly: true;
  sameSite: "strict";
  path: string;
  secure: boolean;
  maxAge: number;
};

export function isStaff(user: Pick<User, "role">): boolean {
  return STAFF_ROLES.has(user.role);
}

/**
 * True while the account's password is the temporary one an admin typed: its holder chooses
 * their own before anything else (#857). An API older than #856 does not say: false.
 */
export function mustChangePassword(user: Pick<User, "password_change_required">): boolean {
  return user.password_change_required === true;
}

export function cookieOptions(maxAge: number): CookieOptions {
  return {
    httpOnly: true,
    sameSite: "strict",
    path: PANEL_PATH,
    secure: DEPLOYED.has(process.env.APP_ENV ?? ""),
    maxAge,
  };
}

/** REFRESH_TOKEN_TTL_SECONDS: the API's refresh token lifetime, mirrored (never a literal). */
export function refreshTokenTtlSeconds(): number {
  const seconds = Number(process.env.REFRESH_TOKEN_TTL_SECONDS);
  if (!Number.isInteger(seconds) || seconds <= 0) {
    throw new Error("REFRESH_TOKEN_TTL_SECONDS is not set to a positive whole number");
  }
  return seconds;
}

type CookieJar = Awaited<ReturnType<typeof cookies>>;
type Login = { sid: string; userId: string };

/** The login in `jfi_sid` (`<sid>.<user id>`), or null. */
function loginOf(value: string | undefined): Login | null {
  const [sid, userId, ...rest] = (value ?? "").split(".");
  return sid && userId && rest.length === 0 ? { sid, userId } : null;
}

/** A token cookie, `<sid>.<token>`, split; the token itself may contain dots (a JWT). */
function splitToken(value: string | undefined): { sid: string; token: string } | null {
  const dot = (value ?? "").indexOf(".");
  if (value === undefined || dot <= 0 || dot === value.length - 1) return null;
  return { sid: value.slice(0, dot), token: value.slice(dot + 1) };
}

/** Constant time, so a comparison never tells how much of a session id matched. */
function sameSid(left: string, right: string): boolean {
  const a = Buffer.from(left);
  const b = Buffer.from(right);
  return a.length === b.length && timingSafeEqual(a, b);
}

/** The raw token in cookie `name` when it belongs to `login`; null otherwise. */
function tokenOf(jar: CookieJar, name: string, login: Login): string | null {
  const bound = splitToken(jar.get(name)?.value);
  return bound !== null && sameSid(bound.sid, login.sid) ? bound.token : null;
}

/** The access token as an API call's credentials, on top of what `others` already sends. */
function bearer(accessToken: string, others?: RequestInit): RequestInit {
  const headers = new Headers(others?.headers);
  headers.set("Authorization", `Bearer ${accessToken}`);
  return { headers, cache: "no-store" };
}

/** Stores both tokens under the login's `sid`. Only from a server action or a route handler. */
export async function setSession(tokens: AuthResponse, sid: string): Promise<void> {
  const jar = await cookies();
  jar.set(ACCESS_COOKIE, `${sid}.${tokens.access_token}`, cookieOptions(tokens.expires_in));
  jar.set(
    REFRESH_COOKIE,
    `${sid}.${tokens.refresh_token}`,
    cookieOptions(refreshTokenTtlSeconds()),
  );
}

/**
 * A new session: its id, the marker, both tokens, and the value that tells a tab that it is another
 * one (`READER_COOKIE`), which lasts as long as the marker. Only from an action or a route.
 */
export async function startSession(tokens: AuthResponse): Promise<void> {
  const sid = crypto.randomUUID();
  const jar = await cookies();
  const options = cookieOptions(refreshTokenTtlSeconds());
  jar.set(SESSION_COOKIE, `${sid}.${tokens.user.id}`, options);
  jar.set(READER_COOKIE, randomBytes(32).toString("base64url"), {
    ...options,
    httpOnly: false,
    path: READER_COOKIE_PATH,
  });
  await setSession(tokens, sid);
}

/** Whether an answer holds a session: someone, and both of their tokens. */
export function holdsSession(answer: Partial<AuthResponse> | null | undefined): boolean {
  return Boolean(answer?.user?.id && answer.access_token && answer.refresh_token);
}

/** Removes every session cookie. Only callable from a server action or a route handler. */
export async function clearSession(): Promise<void> {
  const jar = await cookies();
  for (const name of SESSION_COOKIES) {
    jar.delete({ name, path: PANEL_PATH });
  }
  jar.delete({ name: READER_COOKIE, path: READER_COOKIE_PATH });
}

/**
 * True for a request from this site: Sec-Fetch-Site same-origin or none (typed in the address
 * bar), or absent (an older browser). Shared by both session routes so they cannot drift.
 */
export function fromThisSite(request: Request): boolean {
  const site = request.headers.get("sec-fetch-site");
  return site === null || site === "same-origin" || site === "none";
}

/**
 * True when a session route may change the session: the request comes from this site
 * (`fromThisSite`) and carries a session cookie of its own. A navigation from another site
 * never carries the Strict cookies, so this holds even in a browser that sends no
 * Sec-Fetch-Site (Safari before 16.4): with nothing to clear, nothing is cleared (#158 V1).
 */
export function mayChangeSession(request: NextRequest): boolean {
  const own = [...SESSION_COOKIES, READER_COOKIE];
  return fromThisSite(request) && own.some((name) => request.cookies.has(name));
}

/**
 * What the panel's auth calls (login, refresh, logout, the password's change) add for the API's
 * per-address limits (#530): the web service's key and the visitor's address from the edge's
 * header, built here on the server. Nothing the browser sent is passed on. Only in a server
 * action or a route handler.
 */
export async function visitorForwarding(): Promise<RequestInit> {
  return { headers: forwardingHeaders(await headers()) };
}

/** Revokes the session's refresh token on the API, best effort: it never throws. */
export async function revoke(refreshToken: string): Promise<void> {
  try {
    await apiPost("/v1/auth/logout", { refresh_token: refreshToken }, await visitorForwarding());
  } catch {
    // The cookies are cleared either way; an unrevoked token expires on its own.
  }
}

async function currentUser(accessToken: string): Promise<User | null> {
  try {
    return await apiGet("/v1/auth/me", bearer(accessToken));
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

type StaffSession = { user: User; accessToken: string };

/**
 * The session as the cookies and `/me` describe it: the staff member with the login's access
 * token, or where a server component goes instead. That is the one-time refresh when the
 * login's access token is missing or refused, else the session end (no login, another login's
 * token, another user, not staff).
 */
async function readStaffSession(): Promise<StaffSession | typeof REFRESH_PATH | typeof END_PATH> {
  const jar = await cookies();
  const login = loginOf(jar.get(SESSION_COOKIE)?.value);
  if (login === null) return END_PATH; // tokens without a login are no session
  const accessToken = tokenOf(jar, ACCESS_COOKIE, login);
  if (jar.get(ACCESS_COOKIE) && accessToken === null) return END_PATH; // another login's
  const user = accessToken ? await currentUser(accessToken) : null;
  if (accessToken && user !== null) {
    // Another user than the login's, or the role changed: no panel any more.
    return user.id === login.userId && isStaff(user) ? { user, accessToken } : END_PATH;
  }
  if (tokenOf(jar, REFRESH_COOKIE, login) && !jar.get(REFRESHED_COOKIE)) return REFRESH_PATH;
  return END_PATH;
}

/**
 * The panel page this request asked for (set by src/proxy.ts), when it is a valid return
 * address: the sign-in comes back to it (#464).
 */
async function requestedPanelPath(): Promise<string | null> {
  return safeReturnPath((await headers()).get(PATH_HEADER));
}

/** What a page or an action is for: the panel's work, or the change of a temporary password. */
type Purpose = "panel" | "change";

/** An account with a temporary password is for the change alone, and any other never is (#857). */
function redirectUnlessFor(purpose: Purpose, user: User): void {
  const mustChange = mustChangePassword(user);
  if (purpose === "panel" && mustChange) redirect(CHANGE_PATH);
  if (purpose === "change" && !mustChange) redirect(PANEL_PATH);
}

/** The staff member a server component is for, or a redirect (`requireStaff`). */
async function pageUser(purpose: Purpose): Promise<User> {
  const session = await readStaffSession();
  if (typeof session === "string") redirect(withReturn(session, await requestedPanelPath()));
  redirectUnlessFor(purpose, session.user);
  return session.user;
}

/**
 * The signed-in staff member, for server components. Redirects when there is no valid staff
 * session: to the one-time refresh when the login's access token is missing or refused, else
 * to the session end (no login, another login's token, another user, not staff), carrying the
 * page that was asked for (`?next=`, lib/return-path.ts). An account with a temporary password
 * goes to the change page. Cached per request, so the layout and the page share one `/me` call.
 */
export const requireStaff = cache((): Promise<User> => pageUser("panel"));

/**
 * The signed-in staff member whose password is still temporary, for the change page (#857).
 * The same checks and redirects as `requireStaff()`, except that any other account goes to
 * the panel.
 */
export const requirePasswordChange = cache((): Promise<User> => pageUser("change"));

/**
 * The signed-in staff member's API credentials, for server components that call staff routes.
 * It runs `requireStaff()` first, with the same redirects, so an account that is suspended,
 * demoted, signed out or has a temporary password never gets a header; the token stays on the
 * server. Server actions use `staffActionAuth()` instead.
 */
export async function staffAuth(): Promise<RequestInit> {
  await requireStaff();
  const jar = await cookies();
  const login = loginOf(jar.get(SESSION_COOKIE)?.value);
  const accessToken = login && tokenOf(jar, ACCESS_COOKIE, login);
  // requireStaff just accepted it: fail closed.
  if (!accessToken) redirect(withReturn(END_PATH, await requestedPanelPath()));
  return bearer(accessToken);
}

/** The staff member a server action is for, with their token, or a redirect (`staffActionAuth`). */
async function actionSession(purpose: Purpose): Promise<StaffSession> {
  let session = await readStaffSession();
  if (session === REFRESH_PATH) {
    const refreshed = await refreshStaffSession();
    // The API is busy: the session stays, and the person waits on the busy page (#530). Not the
    // one at the change: its form says so itself, and keeps what was typed (#857).
    if (typeof refreshed !== "string") {
      if (purpose === "change") throw new Error("the API is too busy to renew the session");
      redirect(busyPath(await requestedPanelPath(), refreshed.retryAfterSeconds));
    }
    // Renewed: REFRESHED_COOKIE is set now, so a token still refused ends the session.
    if (refreshed === PANEL_PATH) session = await readStaffSession();
  }
  if (typeof session === "string") {
    await endSession();
    redirect(purpose === "change" ? `${LOGIN_PATH}?${ENDED_PARAM}=1` : LOGIN_PATH);
  }
  redirectUnlessFor(purpose, session.user);
  return session;
}

/**
 * The signed-in staff member's API credentials, for a server action. The same checks as
 * `requireStaff()`, but it never redirects to a session route (see the note at the top): a
 * missing or refused access token is renewed here, once, by the `refreshStaffSession()` the
 * refresh route runs, and the renewed token is checked like any other; a session that cannot
 * be used is ended here (`endSession()`, as the logout action does) and the person goes to
 * the login. A header is only ever given for an account `/me` just named as this login's
 * staff member, whose password is its own: one with a temporary password goes to the change
 * page.
 */
export async function staffActionAuth(): Promise<RequestInit> {
  return bearer((await actionSession("panel")).accessToken);
}

/**
 * The credentials for the change of a temporary password (#857): `staffActionAuth()` with the
 * accounts the other way round (one whose password is its own goes to the panel), plus the
 * visitor's address, since the API counts the tries per caller. Three more differences:
 * - They are for `userId` alone, the account the page was drawn for. When another one has signed
 *   in since, in another tab, the page is drawn again for it: what was typed is not its own.
 * - It throws when the API is too busy to renew the session, which stays.
 * - A session that is over ends at a sign-in that says why (`ENDED_PARAM`): most likely an earlier
 *   try was saved, and its answer lost (#887).
 */
export async function passwordChangeAuth(userId: string): Promise<RequestInit> {
  const { user, accessToken } = await actionSession("change");
  if (user.id !== userId) redirect(CHANGE_PATH);
  return bearer(accessToken, await visitorForwarding());
}

/**
 * A refresh the API could not answer just now (#530): a 429 or a 503 (with its Retry-After, in
 * seconds, when it gave one), or no answer at all (down, timed out). The session is kept.
 */
export type SessionBusy = { busy: true; retryAfterSeconds: number | null };

function busyOf(failure: unknown): SessionBusy | null {
  if (!(failure instanceof ApiError)) return { busy: true, retryAfterSeconds: null };
  if (failure.status !== 429 && failure.status !== 503) return null;
  return { busy: true, retryAfterSeconds: failure.retryAfterSeconds };
}

/**
 * The busy page, carrying the page that was asked for and, when the API's wait is short
 * (1 to BUSY_AUTO_RETRY_MAX_SECONDS), the wait before the page's one retry. Null: no retry.
 */
export function busyPath(returnPath: string | null, waitSeconds: number | null): string {
  const query = new URLSearchParams();
  if (returnPath !== null) query.set(RETURN_PARAM, returnPath);
  if (waitSeconds !== null && waitSeconds >= 1 && waitSeconds <= BUSY_AUTO_RETRY_MAX_SECONDS) {
    query.set(WAIT_PARAM, String(waitSeconds));
  }
  const search = query.toString();
  return search ? `${BUSY_PATH}?${search}` : BUSY_PATH;
}

/**
 * Route handler side of the refresh: one `POST /v1/auth/refresh`, then both cookies rotate.
 * Returns where to go next: the panel on success, the login when the API refused the refresh
 * (session cleared). When the API is busy (`SessionBusy`: 429, 503, no answer) nothing is
 * cleared: the staff member is still signed in (#530). With no refresh cookie it clears
 * nothing: there is nothing to clear. A refresh token of another login (or none) goes to the
 * session end. The new tokens keep the login's sid; the session marker is never written here.
 */
export async function refreshStaffSession(): Promise<string | SessionBusy> {
  const jar = await cookies();
  if (!jar.get(REFRESH_COOKIE)) return LOGIN_PATH;
  const login = loginOf(jar.get(SESSION_COOKIE)?.value);
  const refreshToken = login && tokenOf(jar, REFRESH_COOKIE, login);
  if (!login || !refreshToken) return END_PATH;
  const forwarding = await visitorForwarding();
  let tokens: AuthResponse;
  try {
    tokens = await apiPost("/v1/auth/refresh", { refresh_token: refreshToken }, forwarding);
  } catch (failure) {
    // A 429, a 503 or no answer is the API's moment, not the session's end: the cookies stay
    // (the API answers a retried refresh token within its grace, #152). Anything else (a 401:
    // the refresh token is no longer valid) ends the session, as before.
    const busy = busyOf(failure);
    if (busy) return busy;
    await clearSession();
    return LOGIN_PATH;
  }
  if (!isStaff(tokens.user) || tokens.user.id !== login.userId) {
    await revoke(tokens.refresh_token);
    await clearSession();
    return LOGIN_PATH;
  }
  await setSession(tokens, login.sid);
  jar.set(REFRESHED_COOKIE, "1", cookieOptions(Math.max(1, tokens.expires_in - 1)));
  return PANEL_PATH;
}

/**
 * Ends the session: clears every cookie first, then revokes the refresh token, best effort and
 * bounded by API_TIMEOUT_MS, so the API can never hold or skip the local sign-out.
 */
export async function endSession(): Promise<void> {
  const refreshToken = splitToken((await cookies()).get(REFRESH_COOKIE)?.value)?.token;
  await clearSession();
  if (refreshToken) await revoke(refreshToken); // whichever login's it is: revoke it
}
