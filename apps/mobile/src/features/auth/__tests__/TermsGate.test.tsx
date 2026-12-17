import "@/i18n";

import type { ApiSchema } from "@jack/shared";
import { useLocalSearchParams } from "expo-router";
import { fireEvent, renderRouter, screen, waitFor } from "expo-router/testing-library";
import { createElement } from "react";
import { Text } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";

import {
  callBody,
  callPath,
  callsTo,
  errorResponse,
  installFetchMock,
  jsonResponse,
  resetSecureStore,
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

let fetchMock: FetchMock;

type Answer = () => Promise<Response> | Response;

/** The API: the documents in force, each acceptance, the account (accepted: none required). */
function api(
  documents: TermsDocument[],
  {
    terms = () => jsonResponse(200, { terms_required: true, documents }),
    acceptance = () => jsonResponse(200, doc("terms", true)),
  }: { terms?: Answer; acceptance?: Answer } = {},
) {
  fetchMock.mockImplementation(async (url) => {
    const path = new URL(url).pathname;
    if (path === "/v1/me/terms") return terms();
    if (path === "/v1/me/terms-acceptance") return acceptance();
    if (path === "/v1/auth/me") return jsonResponse(200, { ...user, terms_required: false });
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
});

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

  it("is not shown to an account still in its sign-up flow, which asks on its own", async () => {
    api([doc("terms", false), doc("privacy", false)]);
    signIn({ onboardingUserId: user.id });

    await renderRouter(routes, { initialUrl: "/sign-up" });

    expect(await screen.findByTestId("sign-up-flow")).toBeTruthy();
    expect(screen.queryByTestId("terms-gate")).toBeNull();
    expect(callsTo(fetchMock, "/v1/me/terms")).toHaveLength(0);
  });
});
