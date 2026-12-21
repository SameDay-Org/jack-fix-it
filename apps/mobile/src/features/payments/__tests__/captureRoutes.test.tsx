import "@/i18n";

import { router } from "expo-router";
import { act, renderRouter, screen } from "expo-router/testing-library";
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
import PaymentMethodsLayout from "../../../app/(app)/account/payment-methods/_layout";
import PaymentCardRoute from "../../../app/(app)/account/payment-methods/[id]";
import PaymentMethodsRoute from "../../../app/(app)/account/payment-methods/index";
import ProLayout from "../../../app/(app)/pro/_layout";
import AuthLayout, { unstable_settings } from "../../../app/(auth)/_layout";
import { METRICS, SIGNED_OUT, WithQuery } from "../../auth/__tests__/helpers";
import { SessionGate } from "../../auth/SessionGate";
import { MASTER, VISA } from "../../payment-methods/__tests__/helpers";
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
const SESSION_CUSTOMER: MockSession = { ...SESSION_PRO, user: { ...user, role: "customer" } };
// The wallet the customer's Payment methods lists (the saved-card sheet reads it from there).
const mockApiGet = jest.fn(async () => [VISA, MASTER]);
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
    isCurrentGeneration: () => true,
    SessionExpiredError: class SessionExpiredError extends Error {},
    apiGet: () => mockApiGet(),
    apiPost: jest.fn(),
    apiDelete: jest.fn(),
  };
});
jest.mock("@/features/payments/paymentSheet", () => ({ openSetupSheet: jest.fn() }));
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

/** Whether the screen `key` holds the capture block (taken after it was last released). */
function holding(key: string): boolean {
  // Each screen holds `<type>#<instance>` (#801).
  const mine = (k: string | undefined) => k?.startsWith(`${key}#`) === true;
  const taken = prevent.mock.calls.flatMap(([k], i) =>
    mine(k) ? [prevent.mock.invocationCallOrder[i] ?? 0] : [],
  );
  const released = allow.mock.calls.flatMap(([k], i) =>
    mine(k) ? [allow.mock.invocationCallOrder[i] ?? 0] : [],
  );
  return Math.max(0, ...taken) > Math.max(0, ...released);
}

/**
 * The block on the device, replayed as the library keeps it: its keys, taken and released in call
 * order; on while any key holds it.
 */
function blockOn(): boolean {
  const calls = [
    ...prevent.mock.calls.map(([key], i) => ({
      key,
      take: true,
      at: prevent.mock.invocationCallOrder[i] ?? 0,
    })),
    ...allow.mock.calls.map(([key], i) => ({
      key,
      take: false,
      at: allow.mock.invocationCallOrder[i] ?? 0,
    })),
  ].sort((a, b) => a.at - b.at);
  const keys = new Set<string | undefined>();
  for (const { key, take } of calls) {
    if (take) keys.add(key);
    else keys.delete(key);
  }
  return keys.size > 0;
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
  "(app)/account/payment-methods/_layout": PaymentMethodsLayout,
  "(app)/account/payment-methods/index": PaymentMethodsRoute,
  "(app)/account/payment-methods/[id]": PaymentCardRoute,
};

let os: jest.ReplaceProperty<typeof Platform.OS>;
beforeEach(() => {
  os = jest.replaceProperty(Platform, "OS", "ios");
  mockSession.state = SESSION_PRO;
  for (const mock of [prevent, allow, enable, disable, mockApiGet]) mock.mockClear();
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

describe("the saved-card sheet over the wallet (#487)", () => {
  it.each(["ios", "android"] as const)(
    "%s: the block stays on from the wallet through a card's sheet and back; Home clears it",
    async (platform) => {
      os.replaceValue(platform);
      mockSession.state = SESSION_CUSTOMER;
      const blur = platform === "ios";
      const result = await renderRouter(routes, { initialUrl: "/account/payment-methods" });
      await act(async () => undefined); // the wallet listed
      expect(mockApiGet).toHaveBeenCalled();
      expect([holding("payment-methods"), blockOn(), blurOn()]).toEqual([true, true, blur]);

      await act(async () =>
        router.push({ pathname: "/account/payment-methods/[id]", params: { id: MASTER.id } }),
      );
      expect(result.getPathname()).toBe(`/account/payment-methods/${MASTER.id}`);
      expect(screen.getAllByText(/4444/).length).toBeGreaterThan(0); // the card's data on screen
      expect([holding("payment-card"), blockOn(), blurOn()]).toEqual([true, true, blur]);

      await act(async () => router.back());
      expect(result.getPathname()).toBe("/account/payment-methods");
      expect([holding("payment-card"), holding("payment-methods"), blockOn(), blurOn()]).toEqual([
        false,
        true,
        true,
        blur,
      ]);

      await act(async () => router.back());
      expect(result.getPathname()).toBe("/");
      expect([blockOn(), blurOn()]).toEqual([false, false]);
      if (!blur) expect(enable).not.toHaveBeenCalled();
    },
  );
});
