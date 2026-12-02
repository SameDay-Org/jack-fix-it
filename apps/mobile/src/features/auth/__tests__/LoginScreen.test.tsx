import "@/i18n";

import { act, fireEvent, screen } from "@testing-library/react-native";
import { Redirect, router, useLocalSearchParams, useNavigation } from "expo-router";
import {
  AccessibilityInfo,
  Keyboard,
  Platform,
  StyleSheet,
  type KeyboardEvent,
  type KeyboardEventName,
} from "react-native";

import { ApiError, login } from "@/api";
import { moveAccessibilityFocus } from "@/components/ui";
import { tokens } from "@/theme";

import { user } from "../../../api/__tests__/helpers";
import { sessionStore } from "../../../api/session";
import { LoginScreen } from "../LoginScreen";
import { createPanelHandoff, type PanelHandoff } from "../panelHandoff";
import { METRICS, renderInSafeArea, SIGNED_OUT } from "./helpers";

jest.mock(
  "../../../api/config",
  () => jest.requireActual("../../../api/__tests__/helpers").configMock,
);
jest.mock(
  "expo-secure-store",
  () => jest.requireActual("../../../api/__tests__/helpers").secureStoreMock,
);
jest.mock("@/api", () => ({ ...jest.requireActual("@/api"), login: jest.fn() }));
jest.mock("expo-router", () => ({
  router: { push: jest.fn(), replace: jest.fn(), back: jest.fn(), canGoBack: jest.fn(() => true) },
  Redirect: jest.fn(() => null),
  useLocalSearchParams: jest.fn(() => ({})),
  // The focus effect (hardware back while focused) runs only where a test calls it.
  useFocusEffect: jest.fn(),
  useIsFocused: jest.fn(() => true),
  // The stack's events: `transitionEnd` tells the content its screen has appeared.
  useNavigation: jest.fn(() => ({ addListener: jest.fn(() => jest.fn()) })),
}));
jest.mock("@/components/ui", () => ({
  ...jest.requireActual("@/components/ui"),
  moveAccessibilityFocus: jest.fn(),
}));
jest.mock("expo-status-bar", () => ({ StatusBar: () => null, useVerticalBarEdgeIOS: () => null }));
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

async function fillAndSubmit(address: string, secret: string) {
  await fireEvent.changeText(screen.getByLabelText("Email"), address);
  await fireEvent.changeText(screen.getByLabelText("Password"), secret);
  await fireEvent.press(screen.getByRole("button", { name: "Log in" }));
}

let handoff: PanelHandoff = createPanelHandoff();

// The evidence emulator: the content area under the status bar is 592 dp tall, and the keyboard's
// top edge is at y 381 on screen. A layout event goes through `persist()` in the avoider.
const AREA_HEIGHT = 592;
const KEYBOARD_TOP = 381;
const AREA = {
  nativeEvent: { layout: { x: 0, y: 0, width: 320, height: AREA_HEIGHT } },
  persist: () => undefined,
};
const keyboardAt = (screenY: number): KeyboardEvent => ({
  duration: 0,
  easing: "keyboard",
  startCoordinates: { screenX: 0, screenY: METRICS.frame.height, width: 320, height: 0 },
  endCoordinates: { screenX: 0, screenY, width: 320, height: METRICS.frame.height - screenY },
  isEventFromThisApp: true,
});

/** RN's keyboard events, captured: the avoider and the ScrollView subscribe when they mount. */
let keyboardListeners: { type: KeyboardEventName; listener: (event: KeyboardEvent) => void }[] = [];
const emitKeyboard = (type: KeyboardEventName, event: KeyboardEvent) =>
  keyboardListeners
    .filter((entry) => entry.type === type)
    .forEach(({ listener }) => listener(event));
/** Lays the avoider out over the content area, then opens the keyboard the way `os` reports it. */
const openKeyboard = async (os: "android" | "ios") => {
  await act(async () =>
    fireEvent(screen.getByTestId("login-screen-keyboard-avoider"), "layout", AREA),
  );
  await act(async () =>
    emitKeyboard(os === "ios" ? "keyboardWillShow" : "keyboardDidShow", keyboardAt(KEYBOARD_TOP)),
  );
};

describe("LoginScreen", () => {
  beforeEach(() => {
    handoff = createPanelHandoff();
  });

  beforeEach(() => {
    sessionStore.setState(SIGNED_OUT);
    jest.mocked(login).mockReset();
    jest.mocked(Redirect).mockClear();
    jest.spyOn(AccessibilityInfo, "announceForAccessibility").mockImplementation(() => undefined);
    keyboardListeners = [];
    jest.spyOn(Keyboard, "addListener").mockImplementation((type, listener) => {
      keyboardListeners.push({ type, listener: listener as (event: KeyboardEvent) => void });
      return { remove: jest.fn() };
    });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it.each(["android", "ios"] as const)(
    "CredentialsForm keeps clear of the keyboard on %s: the form ends at the keyboard's top",
    async (os) => {
      jest.replaceProperty(Platform, "OS", os);
      await renderInSafeArea(<LoginScreen />, handoff);

      await openKeyboard(os);

      // The area spans y 24 to 616 on screen; without the status-bar offset it would stop 24 dp
      // short of the padding it needs and end under the keyboard.
      const { paddingBottom } = StyleSheet.flatten(
        screen.getByTestId("login-screen-keyboard-avoider").props.style,
      );
      expect(METRICS.insets.top + AREA_HEIGHT - paddingBottom).toBe(KEYBOARD_TOP);
    },
  );

  it.each([
    [401, "invalid_credentials", "Email or password is incorrect."],
    [403, "account_suspended", "This account is suspended. Contact support."],
    [429, "rate_limited", "Too many attempts. Try again in a moment."],
  ])("maps %s %s to its message", async (status, code, message) => {
    jest.mocked(login).mockRejectedValue(new ApiError(status, code));
    await renderInSafeArea(<LoginScreen />, handoff);

    await fillAndSubmit("maria@example.com", "correct horse battery");

    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(AccessibilityInfo.announceForAccessibility).toHaveBeenCalledWith(message);
  });

  it("submits the normalized email with the current-password autofill intent and no reset link", async () => {
    jest.mocked(login).mockResolvedValue(undefined);
    await renderInSafeArea(<LoginScreen />, handoff);

    expect(screen.getByLabelText("Password").props.textContentType).toBe("password");
    expect(screen.getByLabelText("Password").props.autoComplete).toBe("current-password");
    expect(screen.queryByText(/forgot/i)).toBeNull();

    await fillAndSubmit("Maria@Example.com", "correct horse battery");

    expect(login).toHaveBeenCalledWith({
      email: "maria@example.com",
      password: "correct horse battery",
    });
  });

  /** The account in the store, signed in on its sign-up flow: it left the flow for Welcome. */
  const onFlow = () =>
    sessionStore.setState({
      ...SIGNED_OUT,
      status: "signedIn",
      user,
      accessToken: "access",
      accessTokenExpiresAt: Date.now() + 60_000,
      onboardingUserId: user.id,
    });
  const redirectedTo = () => jest.mocked(Redirect).mock.calls.map(([props]) => props.href);

  it("the account that left its sign-up flow logs in again and resumes the flow", async () => {
    onFlow();
    // The session keeps the account on its flow, as `applyAuth` does for the same account.
    jest.mocked(login).mockImplementation(async () => onFlow());
    await renderInSafeArea(<LoginScreen />, handoff);
    expect(redirectedTo()).toEqual([]); // nothing moves before the login

    await fillAndSubmit("maria@example.com", "correct horse battery");

    expect(redirectedTo()).toContain("/(auth)/sign-up");
  });

  it("another account's login ends the flow and leaves the routing to the gate", async () => {
    onFlow();
    jest.mocked(login).mockImplementation(async () =>
      sessionStore.setState({
        ...sessionStore.getState(),
        user: { ...user, id: "other-account" },
        onboardingUserId: null,
      }),
    );
    await renderInSafeArea(<LoginScreen />, handoff);

    await fillAndSubmit("ana@example.com", "correct horse battery");

    expect(redirectedTo()).toEqual([]);
  });

  describe("reached from Welcome's panel", () => {
    const { transitionMs } = tokens.motion;
    const LAYOUT = { nativeEvent: { layout: { x: 0, y: 0, width: 320, height: 600 } } };
    const rootOpacity = () =>
      (
        screen.getByTestId("login-screen-root").props.jestAnimatedStyle as {
          value: { opacity: number };
        }
      ).value.opacity;
    let showScreen: () => void;
    /** Laid out and shown by the stack: with the panel risen, the content enters. */
    const ready = async () => {
      await act(async () =>
        fireEvent(screen.getByTestId("login-screen-content"), "layout", LAYOUT),
      );
      await act(async () => showScreen());
    };
    beforeEach(() => {
      jest.useFakeTimers();
      jest.mocked(useLocalSearchParams).mockReturnValue({ from: "welcome" });
      jest.mocked(router.back).mockClear();
      handoff.store.setState({ phase: "risen", bar: "light" });
      jest.mocked(useNavigation).mockReturnValue({
        addListener: jest.fn((_type: string, listener: (event: object) => void) => {
          showScreen = () => listener({ data: { closing: false } });
          return jest.fn();
        }),
      } as never);
    });
    afterEach(() => {
      jest.useRealTimers();
      jest.mocked(useLocalSearchParams).mockReturnValue({});
    });

    it("content enters after the panel settles, then focus moves to the title", async () => {
      jest.mocked(moveAccessibilityFocus).mockClear();
      await renderInSafeArea(<LoginScreen />, handoff);
      expect(rootOpacity()).toBe(0);
      await ready();

      await act(async () => jest.advanceTimersByTime(transitionMs * 1.5));

      expect(rootOpacity()).toBe(1);
      expect(moveAccessibilityFocus).toHaveBeenCalledTimes(1);
      expect(jest.mocked(moveAccessibilityFocus).mock.calls[0][0]).toBeTruthy(); // the title node
      expect(screen.getByRole("header", { name: "Welcome back" })).toBeTruthy();
    });

    it("the entrance runs once when the keyboard re-lays out the form", async () => {
      jest.replaceProperty(Platform, "OS", "android");
      jest.mocked(moveAccessibilityFocus).mockClear();
      await renderInSafeArea(<LoginScreen />, handoff);
      await ready();
      await act(async () => jest.advanceTimersByTime(transitionMs * 1.5));
      expect(moveAccessibilityFocus).toHaveBeenCalledTimes(1);
      const settledOpacity = rootOpacity();

      // The keyboard opens: the avoider pads, and the content is laid out again, shorter.
      await openKeyboard("android");
      const shorter = { nativeEvent: { layout: { x: 0, y: 0, width: 320, height: 357 } } };
      await act(async () =>
        fireEvent(screen.getByTestId("login-screen-content"), "layout", shorter),
      );
      await act(async () => jest.advanceTimersByTime(transitionMs * 1.5));

      expect(rootOpacity()).toBe(settledOpacity);
      expect(moveAccessibilityFocus).toHaveBeenCalledTimes(1);
    });

    it("the screen fades as one layer, and takes no taps before its content is in", async () => {
      await renderInSafeArea(<LoginScreen />, handoff);
      const root = screen.getByTestId("login-screen-root");
      expect(root.props.needsOffscreenAlphaCompositing).toBe(true);
      expect(root.props.pointerEvents).toBe("none");
    });

    it("back fades the content out before it pops", async () => {
      await renderInSafeArea(<LoginScreen />, handoff);
      await ready();
      await act(async () => jest.advanceTimersByTime(transitionMs * 2));

      await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
      expect(router.back).not.toHaveBeenCalled();
      await act(async () => jest.advanceTimersByTime(transitionMs * 1.5));
      expect(rootOpacity()).toBe(0);
      expect(router.back).toHaveBeenCalledTimes(1);
    });
  });
});
