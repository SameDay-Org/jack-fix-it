import { act, renderHook } from "@testing-library/react-native";
import { allowScreenCaptureAsync, preventScreenCaptureAsync } from "expo-screen-capture";

import { navigation } from "../../quotes/__tests__/helpers";
import { useCaptureProtection } from "../useCaptureProtection";

// Runs a focus effect on every focus and cleans it up on blur, as React Navigation does.
jest.mock("expo-router", () => jest.requireActual("../../quotes/__tests__/helpers").routerMock);

const prevent = jest.mocked(preventScreenCaptureAsync);
const allow = jest.mocked(allowScreenCaptureAsync);

beforeEach(() => {
  navigation.reset();
  prevent.mockClear();
  allow.mockClear();
});

describe("useCaptureProtection (#487)", () => {
  it("holds its key while focused, releases it on blur, and takes it again on focus", async () => {
    await renderHook(() => useCaptureProtection("wallet"));
    expect(prevent.mock.calls).toEqual([["wallet"]]);
    expect(allow).not.toHaveBeenCalled();

    await act(async () => navigation.setFocused(false));
    expect(allow.mock.calls).toEqual([["wallet"]]);

    await act(async () => navigation.setFocused(true));
    expect(prevent.mock.calls).toEqual([["wallet"], ["wallet"]]);
  });

  it("releases its key on unmount", async () => {
    const { unmount } = await renderHook(() => useCaptureProtection("wallet"));
    await unmount();
    expect(allow.mock.calls).toEqual([["wallet"]]);
  });

  it("holds nothing while inactive; turning it on takes the key, off releases it", async () => {
    const { rerender } = await renderHook(
      ({ active }: { active: boolean }) => useCaptureProtection("panel", active),
      { initialProps: { active: false } },
    );
    expect(prevent).not.toHaveBeenCalled();

    await rerender({ active: true });
    expect(prevent.mock.calls).toEqual([["panel"]]);

    await rerender({ active: false });
    expect(allow.mock.calls).toEqual([["panel"]]);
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
