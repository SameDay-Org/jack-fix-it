import "@/i18n";

import { router } from "expo-router";
import { act, renderRouter } from "expo-router/testing-library";
import {
  allowScreenCaptureAsync,
  disableAppSwitcherProtectionAsync,
  enableAppSwitcherProtectionAsync,
  preventScreenCaptureAsync,
} from "expo-screen-capture";
import { createElement } from "react";
import { Platform, Text } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { user } from "../../../api/__tests__/helpers";
import AppLayout, { unstable_settings as appSettings } from "../../../app/(app)/_layout";
import ProLayout from "../../../app/(app)/pro/_layout";
import AuthLayout, { unstable_settings } from "../../../app/(auth)/_layout";
import { METRICS, SIGNED_OUT, WithQuery } from "../../auth/__tests__/helpers";
import { SessionGate } from "../../auth/SessionGate";
import { TabsLayout } from "../../tabs/TabsLayout";
import { useCaptureProtection } from "../useCaptureProtection";

// The capture block under the real router and session gate (#487): its focus effects, the
// pushed money screens, and a sign-out that takes the signed-in group away.
const { accessToken: _a, accessTokenExpiresAt: _b, ...SESSION_SIGNED_OUT } = SIGNED_OUT;
type MockSession = ReturnType<typeof import("@/api").useSession>;
const SESSION_PRO: MockSession = {
  ...SESSION_SIGNED_OUT,
  status: "signedIn",
  user: { ...user, role: "pro" },
};
const mockSession = {
  state: SESSION_PRO as MockSession,
  listeners: new Set<() => void>(),
  set(next: MockSession) {
    this.state = next;
    this.listeners.forEach((listener) => listener());
  },
};

jest.mock("@/api", () => {
  const { useSyncExternalStore } = jest.requireActual<typeof import("react")>("react");
  return {
    useSession: () =>
      useSyncExternalStore(
        (listener: () => void) => {
          mockSession.listeners.add(listener);
          return () => mockSession.listeners.delete(listener);
        },
        () => mockSession.state,
      ),
    logout: jest.fn(async () => undefined),
    restoreSession: jest.fn(async () => undefined),
    onSignOut: jest.fn(() => () => undefined),
    beforeSignOut: jest.fn(() => () => undefined),
    sessionGeneration: () => 0,
    useSessionGeneration: () => 1,
  };
});
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const prevent = jest.mocked(preventScreenCaptureAsync);
const allow = jest.mocked(allowScreenCaptureAsync);
const enable = jest.mocked(enableAppSwitcherProtectionAsync);
const disable = jest.mocked(disableAppSwitcherProtectionAsync);

/** Whether the last call left the switcher blur on (an enable after the last disable). */
function blurOn(): boolean {
  const lastOn = Math.max(0, ...enable.mock.invocationCallOrder);
  const lastOff = Math.max(0, ...disable.mock.invocationCallOrder);
  return lastOn > lastOff;
}

/** Whether `key` holds the capture block (taken after it was last released). */
function holding(key: string): boolean {
  const taken = prevent.mock.calls.flatMap(([k], i) =>
    k === key ? [prevent.mock.invocationCallOrder[i] ?? 0] : [],
  );
  const released = allow.mock.calls.flatMap(([k], i) =>
    k === key ? [allow.mock.invocationCallOrder[i] ?? 0] : [],
  );
  return Math.max(0, ...taken) > Math.max(0, ...released);
}

function MoneyScreen({ name }: { name: string }) {
  useCaptureProtection(name);
  return <Text>{name}</Text>;
}

const routes = {
  _layout: () =>
    createElement(
      SafeAreaProvider,
      { initialMetrics: METRICS },
      createElement(WithQuery, null, createElement(SessionGate)),
    ),
  "(auth)/_layout": { default: AuthLayout, unstable_settings },
  "(auth)/welcome": () => <Text>welcome</Text>,
  "(auth)/login": () => <Text>login</Text>,
  "(app)/_layout": { default: AppLayout, unstable_settings: appSettings },
  "(app)/(tabs)/_layout": TabsLayout,
  "(app)/(tabs)/index": () => <Text>home</Text>,
  "(app)/pro/_layout": ProLayout,
  "(app)/pro/earnings": () => <MoneyScreen name="earnings" />,
  "(app)/pro/payouts": () => <MoneyScreen name="payouts" />,
};

let os: jest.ReplaceProperty<typeof Platform.OS>;
beforeEach(() => {
  os = jest.replaceProperty(Platform, "OS", "ios");
  mockSession.state = SESSION_PRO;
  for (const mock of [prevent, allow, enable, disable]) mock.mockClear();
});
afterEach(() => os.restore());

describe("money screens under the real router (#487)", () => {
  it("a money screen pushed over another keeps both blocks on; Home in front clears them", async () => {
    const result = await renderRouter(routes, { initialUrl: "/pro/earnings" });
    expect(holding("earnings")).toBe(true);
    expect(blurOn()).toBe(true);

    await act(async () => router.push("/pro/payouts"));
    expect(result.getPathname()).toBe("/pro/payouts");
    expect([holding("earnings"), holding("payouts"), blurOn()]).toEqual([false, true, true]);

    await act(async () => router.back());
    expect(result.getPathname()).toBe("/pro/earnings");
    expect([holding("earnings"), holding("payouts"), blurOn()]).toEqual([true, false, true]);

    await act(async () => router.back());
    expect(result.getPathname()).toBe("/");
    expect([holding("earnings"), blurOn()]).toEqual([false, false]);
  });

  it("a sign-out on a money screen releases its capture block and the switcher blur", async () => {
    const result = await renderRouter(routes, { initialUrl: "/pro/payouts" });
    expect([holding("payouts"), blurOn()]).toEqual([true, true]);

    await act(async () => mockSession.set(SESSION_SIGNED_OUT));

    expect(result.getPathname()).toBe("/welcome");
    expect([holding("payouts"), blurOn()]).toEqual([false, false]);
  });
});
