import "@/i18n";

import type { ApiSchema } from "@jack/shared";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useLocalSearchParams } from "expo-router";
import { act, fireEvent, renderRouter, screen, waitFor } from "expo-router/testing-library";
import { createElement } from "react";
import { Text } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { beforeSignOut, sessionGeneration, setSessionUser } from "@/api";
import { termsQueryKey } from "@/features/legal";

import {
  authResponse,
  callBody,
  callPath,
  callsTo,
  deferred,
  errorResponse,
  installFetchMock,
  jsonResponse,
  resetSecureStore,
  seedRefreshToken,
  user,
  type FetchMock,
} from "../../../api/__tests__/helpers";
import { sessionStore } from "../../../api/session";
import AppLayout, { unstable_settings as appSettings } from "../../../app/(app)/_layout";
import AuthLayout, { unstable_settings } from "../../../app/(auth)/_layout";
import { SessionGate } from "../SessionGate";
import { METRICS, SIGNED_OUT, WithQuery } from "./helpers";

jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
);
jest.mock(
  "expo-secure-store",
  () => jest.requireActual("../../../api/__tests__/helpers").secureStoreMock,
);
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock("expo-web-browser");
// The real session, with a spy on the one door the gate stores the refreshed account through.
jest.mock("@/api", () => {
  const actual = jest.requireActual<typeof import("@/api")>("@/api");
  return { ...actual, setSessionUser: jest.fn(actual.setSessionUser) };
});
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

type TermsDocument = ApiSchema<"TermsDocumentOut">;

const doc = (kind: TermsDocument["kind"], accepted: boolean): TermsDocument => ({
  kind,
  version: `${kind}-v2`,
  accepted,
  accepted_at: accepted ? "2026-12-01T00:00:00Z" : null,
});

/** A job screen: where a deep link lands once the gate lets the account through. */
function JobStub() {
  const { id } = useLocalSearchParams<{ id: string }>();
  return <Text testID="job-screen">{`job ${id}`}</Text>;
}

const routes = {
  _layout: () =>
    createElement(
      SafeAreaProvider,
      { initialMetrics: METRICS },
      createElement(WithQuery, null, createElement(SessionGate)),
    ),
  "(auth)/_layout": { default: AuthLayout, unstable_settings },
  "(auth)/welcome": () => <Text testID="public-welcome">Welcome</Text>,
  "(auth)/sign-up": () => <Text testID="sign-up-flow">Sign-up</Text>,
  "(app)/_layout": { default: AppLayout, unstable_settings: appSettings },
  "(app)/(tabs)/index": () => <Text testID="app-home">Home</Text>,
  "(app)/jobs/[id]": JobStub,
};

/** The same routes, with a Query cache the test can read. */
const routesWith = (client: QueryClient) => ({
  ...routes,
  _layout: () =>
    createElement(
      SafeAreaProvider,
      { initialMetrics: METRICS },
      createElement(QueryClientProvider, { client }, createElement(SessionGate)),
    ),
});
const testClient = () =>
  new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, retry: false } } });

let fetchMock: FetchMock;

type Answer = () => Promise<Response> | Response;

/** The API: the documents in force, each acceptance, the account (accepted: none required). */
function api(
  documents: TermsDocument[],
  {
    terms = () => jsonResponse(200, { terms_required: true, documents }),
    acceptance = () => jsonResponse(200, doc("terms", true)),
    me = () => jsonResponse(200, { ...user, terms_required: false }),
  }: { terms?: Answer; acceptance?: Answer; me?: Answer } = {},
) {
  fetchMock.mockImplementation(async (url) => {
    const path = new URL(url).pathname;
    if (path === "/v1/me/terms") return terms();
    if (path === "/v1/me/terms-acceptance") return acceptance();
    if (path === "/v1/auth/me") return me();
    return jsonResponse(204);
  });
}

const signIn = (overrides: { onboardingUserId?: string } = {}, role: "customer" | "pro" = "pro") =>
  sessionStore.setState({
    ...SIGNED_OUT,
    status: "signedIn",
    user: { ...user, role, terms_required: true },
    accessToken: "access-terms",
    accessTokenExpiresAt: Date.now() + 900_000,
    ...overrides,
  });

const consent = () => screen.findByRole("checkbox");
const agree = () => screen.getByRole("button", { name: "Agree and continue" });
const paths = () => fetchMock.mock.calls.map(callPath);

beforeEach(() => {
  jest.spyOn(console, "warn").mockImplementation(() => undefined);
  resetSecureStore();
  sessionStore.setState(SIGNED_OUT);
  fetchMock = installFetchMock();
  jest.mocked(setSessionUser).mockClear();
});

/**
 * An answer the test holds: the app waits on it until `release`, and `state.read` turns true once
 * the app has read its body, after which only microtasks are left of what that answer starts.
 */
function heldAnswer(body: unknown) {
  const gate = deferred<void>();
  const state = { read: false };
  const answer = jsonResponse(200, body);
  const read = <T,>(value: Promise<T>) => {
    state.read = true;
    return value;
  };
  const response = {
    ...answer,
    json: () => read(answer.json()),
    text: () => read(answer.text()),
  } as Response;
  return { state, release: () => gate.resolve(), promise: gate.promise.then(() => response) };
}

/** Lets a released answer be read and whatever it would start run to its end. */
async function settle(answer: { state: { read: boolean } }) {
  await waitFor(() => expect(answer.state.read).toBe(true));
  await act(async () => {
    for (let tick = 0; tick < 20; tick += 1) await Promise.resolve();
  });
}

afterEach(() => jest.restoreAllMocks());

describe("the terms gate (#673)", () => {
  it("comes before any app screen, with the role's consent and its 48 dp document rows", async () => {
    api([doc("terms", false), doc("privacy", false), doc("pro_agreement", false)]);
    signIn();

    await renderRouter(routes, { initialUrl: "/" });

    expect(await consent()).not.toBeChecked();
    expect(screen.getByText("Review our terms")).toBeTruthy();
    expect(screen.getAllByRole("link").map((row) => row.props.accessibilityLabel)).toEqual([
      "Terms of Service",
      "Privacy Policy",
      "Pro Agreement",
    ]);
    expect(screen.queryByTestId("app-home")).toBeNull();
  });

  it("agrees only once checked: posts what is left, re-reads the account, opens the app", async () => {
    api([doc("terms", true), doc("privacy", false)]);
    signIn({}, "customer");
    const view = await renderRouter(routes, { initialUrl: "/" });

    await fireEvent.press(await consent());
    expect(agree()).toBeEnabled();
    await fireEvent.press(await consent()); // unchecked again: disabled
    expect(agree()).toBeDisabled();
    await fireEvent.press(await consent());
    await fireEvent.press(agree());

    expect(await screen.findByTestId("app-home")).toBeTruthy();
    expect(view.getPathname()).toBe("/");
    const posts = callsTo(fetchMock, "/v1/me/terms-acceptance");
    expect(posts.map(callBody)).toEqual([{ kind: "privacy", version: "privacy-v2" }]);
    expect(paths().indexOf("/v1/auth/me")).toBeGreaterThan(
      paths().indexOf("/v1/me/terms-acceptance"),
    );
    expect(sessionStore.getState().user?.terms_required).toBe(false);
  });

  it("keeps a deep link waiting behind it, and opens it once agreed", async () => {
    api([doc("terms", false), doc("privacy", false), doc("pro_agreement", false)]);
    signIn();
    const view = await renderRouter(routes, { initialUrl: "/jobs/job-42" });

    await fireEvent.press(await consent());
    expect(screen.queryByTestId("job-screen")).toBeNull();
    await fireEvent.press(agree());

    expect(await screen.findByText("job job-42")).toBeTruthy();
    expect(view.getPathname()).toBe("/jobs/job-42");
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(3);
  });

  it("lets the account log out instead", async () => {
    api([doc("terms", false), doc("privacy", false)]);
    signIn({}, "customer");
    await renderRouter(routes, { initialUrl: "/" });

    await consent();
    await fireEvent.press(screen.getByRole("button", { name: "Log out" }));

    expect(await screen.findByTestId("public-welcome")).toBeTruthy();
    expect(sessionStore.getState().status).toBe("signedOut");
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(0);
  });

  it("shows placeholders while the documents load, with Log out already there", async () => {
    let answer: (response: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => (answer = resolve));
    api([doc("terms", false), doc("privacy", false)], { terms: () => pending });
    signIn({}, "customer");
    await renderRouter(routes, { initialUrl: "/" });

    expect(await screen.findByTestId("terms-gate-loading")).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.getByRole("button", { name: "Log out" })).toBeEnabled();

    answer(jsonResponse(200, { terms_required: true, documents: [doc("terms", false)] }));
    expect(await consent()).toBeTruthy();
  });

  it.each([
    ["offline", () => Promise.reject(new TypeError("Network request failed")), /reach John/],
    ["error", () => errorResponse(500, "internal_error"), /Something went wrong/],
  ])("%s: says so and tries again", async (_state, failure, title) => {
    let first = true;
    api([doc("terms", false), doc("privacy", false)], {
      terms: () => {
        if (!first) return jsonResponse(200, { terms_required: true, documents: [] });
        first = false;
        return failure();
      },
    });
    signIn({}, "customer");
    await renderRouter(routes, { initialUrl: "/" });

    expect(await screen.findByText(title)).toBeTruthy();
    expect(screen.queryByTestId("app-home")).toBeNull();
    await fireEvent.press(screen.getByRole("button", { name: "Try again" }));

    // The second read lists nothing left: the account is refreshed and the app opens.
    expect(await screen.findByTestId("app-home")).toBeTruthy();
  });

  it("with nothing left to accept, refreshes the account and goes on, posting nothing", async () => {
    api([doc("terms", true), doc("privacy", true)]);
    signIn({}, "customer");

    await renderRouter(routes, { initialUrl: "/" });

    expect(await screen.findByTestId("app-home")).toBeTruthy();
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(0);
    expect(callsTo(fetchMock, "/v1/auth/me")).toHaveLength(1);
  });

  it("a failed acceptance keeps the gate, says so, and reads the documents again", async () => {
    api([doc("terms", false), doc("privacy", false)], {
      acceptance: () => errorResponse(500, "internal_error"),
    });
    signIn({}, "customer");
    await renderRouter(routes, { initialUrl: "/" });

    await fireEvent.press(await consent());
    await fireEvent.press(agree());

    expect(await screen.findByText("We couldn't save your agreement. Try again.")).toBeTruthy();
    expect(screen.queryByTestId("app-home")).toBeNull();
    await waitFor(() => expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(2));
    expect(sessionStore.getState().user?.terms_required).toBe(true);
  });

  it("with nothing left but the account still required, shows the error, not the app", async () => {
    api([], { me: () => jsonResponse(200, { ...user, role: "pro", terms_required: true }) });
    signIn();

    await renderRouter(routes, { initialUrl: "/" });

    expect(await screen.findByText("Something went wrong")).toBeTruthy();
    expect(screen.queryByTestId("app-home")).toBeNull();
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(0);
  });

  it("logs out while an acceptance is in flight; its late answer sends and restores nothing", async () => {
    const held = heldAnswer(doc("terms", true));
    let posts = 0;
    api([doc("terms", false), doc("privacy", false), doc("pro_agreement", false)], {
      acceptance: () => (++posts === 1 ? held.promise : jsonResponse(200, doc("privacy", true))),
    });
    signIn();
    await renderRouter(routes, { initialUrl: "/" });
    await fireEvent.press(await consent());
    await fireEvent.press(agree());
    await waitFor(() => expect(posts).toBe(1));
    // The acceptance is pending on screen: Agree and continue shows its spinner.
    await waitFor(() => expect(screen.getByTestId("terms-gate-agree")).toBeBusy());

    const logOut = screen.getByRole("button", { name: "Log out" });
    expect(logOut).toBeEnabled();
    await fireEvent.press(logOut);
    expect(await screen.findByTestId("public-welcome")).toBeTruthy();

    held.release();
    await settle(held);

    // The answer belonged to the session that left: the next two are never sent, nor /me.
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(1);
    expect(callsTo(fetchMock, "/v1/auth/me")).toHaveLength(0);
    expect(setSessionUser).not.toHaveBeenCalled();
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(screen.getByTestId("public-welcome")).toBeTruthy();
  });

  it("leaves at the Log out press: busy, Agree off, nothing sent or stored while the sign-out waits", async () => {
    // The sign-out first waits for this device's push token removal, the session still current
    // meanwhile (#752): here that removal is held until the end.
    const removal = deferred<void>();
    const unregister = beforeSignOut(() => removal.promise, { timeoutMs: 60_000 });
    // The first acceptance is held; the fetch mock ignores the abort, so its answer still lands
    // and only the gate's own stop keeps the next one from going out.
    const held = heldAnswer(doc("terms", true));
    let posts = 0;
    api([doc("terms", false), doc("privacy", false), doc("pro_agreement", false)], {
      acceptance: () => (++posts === 1 ? held.promise : jsonResponse(200, doc("privacy", true))),
    });
    const homeRendered = jest.fn();
    function CountedHome() {
      homeRendered();
      return <Text testID="app-home">Home</Text>;
    }
    signIn();
    await renderRouter({ ...routes, "(app)/(tabs)/index": CountedHome }, { initialUrl: "/" });
    await fireEvent.press(await consent());
    await fireEvent.press(agree());
    await waitFor(() => expect(screen.getByTestId("terms-gate-agree")).toBeBusy());

    await fireEvent.press(screen.getByTestId("terms-gate-log-out"));

    expect(screen.getByTestId("terms-gate-log-out")).toBeBusy();
    expect(agree()).toBeDisabled();
    expect(sessionStore.getState().status).toBe("signedIn"); // the sign-out still waits
    held.release();
    await settle(held);
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(1);
    expect(callsTo(fetchMock, "/v1/auth/me")).toHaveLength(0);
    expect(setSessionUser).not.toHaveBeenCalled();
    expect(screen.queryByText("We couldn't save your agreement. Try again.")).toBeNull();
    expect(screen.getByTestId("terms-gate-log-out")).toBeBusy();

    await act(async () => removal.resolve());
    expect(await screen.findByTestId("public-welcome")).toBeTruthy();
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(1);
    expect(homeRendered).not.toHaveBeenCalled();
    unregister();
  });

  it("a token refresh that lands after the Log out press opens nothing: the account is not published", async () => {
    // The access token expired while the gate was open: the acceptance waits for the shared
    // refresh, which lands while the sign-out still waits for the push token removal, with the
    // session current. It answers an account no longer required (#757 review).
    const removal = deferred<void>();
    const unregister = beforeSignOut(() => removal.promise, { timeoutMs: 60_000 });
    const refreshed = heldAnswer({
      ...authResponse(9),
      user: { ...user, role: "customer", terms_required: false },
    });
    api([doc("terms", false), doc("privacy", false)]);
    const standard = fetchMock.getMockImplementation();
    if (!standard) throw new Error("api() routes every call");
    fetchMock.mockImplementation((url, init) =>
      new URL(url).pathname === "/v1/auth/refresh" ? refreshed.promise : standard(url, init),
    );
    const homeRendered = jest.fn();
    function CountedHome() {
      homeRendered();
      return <Text testID="app-home">Home</Text>;
    }
    signIn({}, "customer");
    seedRefreshToken("refresh-before");
    await renderRouter({ ...routes, "(app)/(tabs)/index": CountedHome }, { initialUrl: "/" });
    await fireEvent.press(await consent());
    await act(async () => sessionStore.setState({ accessTokenExpiresAt: 0 }));
    await fireEvent.press(agree());
    await waitFor(() => expect(callsTo(fetchMock, "/v1/auth/refresh")).toHaveLength(1));

    await fireEvent.press(screen.getByTestId("terms-gate-log-out"));
    refreshed.release();
    await settle(refreshed);

    // The tokens are stored (the sign-out's own calls and its revoke use them); the account is not.
    await waitFor(() => expect(sessionStore.getState().accessToken).toBe("access-9"));
    expect(sessionStore.getState()).toMatchObject({ status: "signedIn" });
    expect(sessionStore.getState().user?.terms_required).toBe(true);
    expect(homeRendered).not.toHaveBeenCalled();
    expect(callsTo(fetchMock, "/v1/me/terms-acceptance")).toHaveLength(0);
    expect(callsTo(fetchMock, "/v1/auth/me")).toHaveLength(0);
    expect(setSessionUser).not.toHaveBeenCalled();
    expect(screen.getByTestId("terms-gate-log-out")).toBeBusy();

    await act(async () => removal.resolve());
    expect(await screen.findByTestId("public-welcome")).toBeTruthy();
    expect(homeRendered).not.toHaveBeenCalled();
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(callsTo(fetchMock, "/v1/auth/logout").map(callBody)).toEqual([
      { refresh_token: "refresh-9" },
    ]);
    unregister();
  });

  it("a list on its way at the Log out press never lands in the cache (#757)", async () => {
    const removal = deferred<void>();
    const unregister = beforeSignOut(() => removal.promise, { timeoutMs: 60_000 });
    try {
      const list = heldAnswer({
        terms_required: true,
        documents: [doc("terms", false), doc("privacy", false)],
      });
      api([], { terms: () => list.promise });
      const client = testClient();
      signIn({}, "customer");
      const generation = sessionGeneration();
      await renderRouter(routesWith(client), { initialUrl: "/" });
      expect(await screen.findByTestId("terms-gate-loading")).toBeTruthy();
      await waitFor(() => expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(1));

      await fireEvent.press(screen.getByTestId("terms-gate-log-out"));
      list.release();
      await settle(list);

      // Neither the list nor an error: the query is as it was before it was asked.
      expect(client.getQueryState(termsQueryKey(generation))).toMatchObject({
        status: "pending",
        fetchStatus: "idle",
        data: undefined,
        error: null,
      });
      expect(screen.queryByRole("checkbox")).toBeNull();
      expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(1);

      await act(async () => removal.resolve());
      expect(await screen.findByTestId("public-welcome")).toBeTruthy();
    } finally {
      unregister();
    }
  });

  it("no list is asked while the sign-out waits, whatever asks to refetch (#757)", async () => {
    const removal = deferred<void>();
    const unregister = beforeSignOut(() => removal.promise, { timeoutMs: 60_000 });
    try {
      api([doc("terms", false), doc("privacy", false)]);
      const client = testClient();
      signIn({}, "customer");
      await renderRouter(routesWith(client), { initialUrl: "/" });
      await consent();
      expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(1);

      await fireEvent.press(screen.getByTestId("terms-gate-log-out"));
      await act(async () => {
        await client.invalidateQueries();
        await client.refetchQueries();
      });

      expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(1);
      expect(sessionStore.getState().status).toBe("signedIn"); // the sign-out still waits
      await act(async () => removal.resolve());
      expect(await screen.findByTestId("public-welcome")).toBeTruthy();
      expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(1);
    } finally {
      unregister();
    }
  });

  it("logs out while the refresh is in flight; the late account is never stored", async () => {
    const held = heldAnswer({ ...user, terms_required: false });
    api([doc("terms", true), doc("privacy", true)], { me: () => held.promise });
    signIn({}, "customer");
    await renderRouter(routes, { initialUrl: "/" });
    await waitFor(() => expect(callsTo(fetchMock, "/v1/auth/me")).toHaveLength(1));

    const logOut = screen.getByRole("button", { name: "Log out" });
    expect(logOut).toBeEnabled();
    await fireEvent.press(logOut);
    expect(await screen.findByTestId("public-welcome")).toBeTruthy();

    held.release();
    await settle(held);

    expect(setSessionUser).not.toHaveBeenCalled();
    expect(sessionStore.getState()).toMatchObject({ status: "signedOut", user: null });
    expect(screen.queryByTestId("app-home")).toBeNull();
  });

  it("is not shown to an account still in its sign-up flow, which asks on its own", async () => {
    api([doc("terms", false), doc("privacy", false)]);
    signIn({ onboardingUserId: user.id });

    await renderRouter(routes, { initialUrl: "/sign-up" });

    expect(await screen.findByTestId("sign-up-flow")).toBeTruthy();
    expect(screen.queryByTestId("terms-gate")).toBeNull();
    expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(0);
  });
});
