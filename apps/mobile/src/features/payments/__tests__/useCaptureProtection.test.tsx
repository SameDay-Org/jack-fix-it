import { act, renderHook } from "@testing-library/react-native";
import {
  allowScreenCaptureAsync,
  disableAppSwitcherProtectionAsync,
  enableAppSwitcherProtectionAsync,
  preventScreenCaptureAsync,
} from "expo-screen-capture";
import { Platform } from "react-native";

import { navigation } from "../../quotes/__tests__/helpers";
import { useCaptureProtection } from "../useCaptureProtection";

// Runs a focus effect on every focus and cleans it up on blur, as React Navigation does.
jest.mock("expo-router", () => jest.requireActual("../../quotes/__tests__/helpers").routerMock);

const prevent = jest.mocked(preventScreenCaptureAsync);
const allow = jest.mocked(allowScreenCaptureAsync);
const enable = jest.mocked(enableAppSwitcherProtectionAsync);
const disable = jest.mocked(disableAppSwitcherProtectionAsync);

/** The screen type of the keys a mock was called with: each screen holds `<type>#<instance>`. */
const types = (fn: jest.Mock) => fn.mock.calls.map(([key]: [string]) => key.split("#")[0]);
/** Whether every call of the mocks was made with one and the same key. */
const oneKey = (...fns: jest.Mock[]) =>
  new Set(fns.flatMap((fn) => fn.mock.calls.map(([key]: [string]) => key))).size === 1;

/** The app switcher calls in the order they were made: "on" for enable, "off" for disable. */
function switcherCalls(): string[] {
  const on = enable.mock.invocationCallOrder.map((order) => ({ order, call: "on" }));
  const off = disable.mock.invocationCallOrder.map((order) => ({ order, call: "off" }));
  return [...on, ...off].sort((a, b) => a.order - b.order).map(({ call }) => call);
}

beforeEach(() => {
  navigation.reset();
  prevent.mockClear();
  allow.mockClear();
  enable.mockReset().mockImplementation(async () => undefined);
  disable.mockReset().mockImplementation(async () => undefined);
});

describe("useCaptureProtection (#487)", () => {
  it("holds its key while focused, releases it on blur, and takes it again on focus", async () => {
    await renderHook(() => useCaptureProtection("wallet"));
    expect(types(prevent)).toEqual(["wallet"]);
    expect(allow).not.toHaveBeenCalled();

    await act(async () => navigation.setFocused(false));
    expect(types(allow)).toEqual(["wallet"]);

    await act(async () => navigation.setFocused(true));
    expect(types(prevent)).toEqual(["wallet", "wallet"]);
    expect(oneKey(prevent, allow)).toBe(true);
  });

  it("releases its key on unmount", async () => {
    const { unmount } = await renderHook(() => useCaptureProtection("wallet"));
    await unmount();
    expect(types(allow)).toEqual(["wallet"]);
    expect(oneKey(prevent, allow)).toBe(true);
  });

  it("holds nothing while inactive; turning it on takes the key, off releases it", async () => {
    const { rerender } = await renderHook(
      ({ active }: { active: boolean }) => useCaptureProtection("panel", active),
      { initialProps: { active: false } },
    );
    expect(prevent).not.toHaveBeenCalled();

    await rerender({ active: true });
    expect(types(prevent)).toEqual(["panel"]);

    await rerender({ active: false });
    expect(types(allow)).toEqual(["panel"]);
    expect(oneKey(prevent, allow)).toBe(true);
  });

  it("a failing native call is logged by its class and code only, and breaks nothing", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    const failure = Object.assign(new Error("activity gone, window 0x7f"), {
      code: "E_NO_ACTIVITY",
    });
    prevent.mockRejectedValueOnce(failure);
    allow.mockRejectedValueOnce(failure);
    try {
      const { unmount } = await renderHook(() => useCaptureProtection("wallet"));
      await act(async () => undefined);
      await unmount();
      await act(async () => undefined);
      expect(warn.mock.calls).toEqual([
        ["Screen capture block failed: Error (E_NO_ACTIVITY)"],
        ["Screen capture release failed: Error (E_NO_ACTIVITY)"],
      ]);
    } finally {
      warn.mockRestore();
    }
  });
});

describe("the iOS app switcher blur (#487)", () => {
  let os: jest.ReplaceProperty<typeof Platform.OS>;
  beforeEach(() => {
    os = jest.replaceProperty(Platform, "OS", "ios");
  });
  afterEach(() => os.restore());

  type Owner = { active: boolean };
  const owner = (key: string) =>
    renderHook(({ active }: Owner) => useCaptureProtection(key, active), {
      initialProps: { active: true },
    });

  it("blurs the snapshot while focused, clears it on blur, and blurs it again on focus", async () => {
    const { unmount } = await renderHook(() => useCaptureProtection("earnings"));
    expect(switcherCalls()).toEqual(["on"]);
    expect(enable.mock.calls).toEqual([[0.8]]);

    await act(async () => navigation.setFocused(false));
    expect(switcherCalls()).toEqual(["on", "off"]);

    await act(async () => navigation.setFocused(true));
    expect(switcherCalls()).toEqual(["on", "off", "on"]);

    await unmount();
    expect(switcherCalls()).toEqual(["on", "off", "on", "off"]);
  });

  it.each([
    ["accept-quote", "payment-panel"],
    ["payment-panel", "accept-quote"],
  ])(
    "two protected owners in front keep it until the last leaves (%s leaves first)",
    async (first, last) => {
      const owners = new Map([
        ["accept-quote", await owner("accept-quote")],
        ["payment-panel", await owner("payment-panel")],
      ]);
      expect(switcherCalls()).toEqual(["on"]);

      await owners.get(first)?.rerender({ active: false });
      expect(switcherCalls()).toEqual(["on"]);

      await owners.get(last)?.rerender({ active: false });
      expect(switcherCalls()).toEqual(["on", "off"]);
    },
  );

  it("on Android it is never touched: FLAG_SECURE already blanks the Recents card", async () => {
    os.replaceValue("android");
    const { unmount } = await renderHook(() => useCaptureProtection("earnings"));
    await act(async () => navigation.setFocused(false));
    await act(async () => navigation.setFocused(true));
    await unmount();

    expect(types(prevent)).toEqual(["earnings", "earnings"]);
    expect(types(allow)).toEqual(["earnings", "earnings"]);
    expect(enable).not.toHaveBeenCalled();
    expect(disable).not.toHaveBeenCalled();
  });

  it("the calls follow the focus changes without waiting for the native side", async () => {
    // Native calls that settle only when the test says so, in the reverse order.
    const pending: (() => void)[] = [];
    const later = () => new Promise<void>((resolve) => pending.push(resolve));
    enable.mockImplementation(later);
    disable.mockImplementation(later);

    const wallet = await owner("payment-methods");
    await wallet.rerender({ active: false });
    const payouts = await owner("payouts");
    expect(switcherCalls()).toEqual(["on", "off", "on"]);

    await act(async () => pending.reverse().forEach((resolve) => resolve()));
    expect(switcherCalls()).toEqual(["on", "off", "on"]);

    await payouts.rerender({ active: false });
    expect(switcherCalls()).toEqual(["on", "off", "on", "off"]);
  });

  it("a failed call is logged, and the next focus change still turns it on and off", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    const failure = Object.assign(new Error("no key window"), { code: "E_NO_WINDOW" });
    enable.mockRejectedValueOnce(failure);
    disable.mockRejectedValueOnce(failure);
    try {
      await renderHook(() => useCaptureProtection("earnings"));
      await act(async () => navigation.setFocused(false));
      await act(async () => navigation.setFocused(true));
      await act(async () => navigation.setFocused(false));

      expect(switcherCalls()).toEqual(["on", "off", "on", "off"]);
      expect(warn.mock.calls).toEqual([
        ["App switcher blur failed: Error (E_NO_WINDOW)"],
        ["App switcher blur release failed: Error (E_NO_WINDOW)"],
      ]);
    } finally {
      warn.mockRestore();
    }
  });
});
