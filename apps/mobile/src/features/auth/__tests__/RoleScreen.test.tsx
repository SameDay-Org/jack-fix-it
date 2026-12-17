import "@/i18n";

import { act, fireEvent, screen } from "@testing-library/react-native";
import {
  router,
  useFocusEffect,
  useIsFocused,
  useLocalSearchParams,
  useNavigation,
} from "expo-router";
import { StatusBar } from "expo-status-bar";
import { BackHandler, Platform } from "react-native";
import { useReducedMotion } from "react-native-reanimated";

import { moveAccessibilityFocus } from "@/components/ui";
import { tokens } from "@/theme";

import { createPanelHandoff, type PanelHandoff } from "../panelHandoff";
import { RoleScreen } from "../RoleScreen";
import { inSafeArea, renderInSafeArea } from "./helpers";

jest.mock("expo-router", () => ({
  router: { push: jest.fn(), replace: jest.fn(), back: jest.fn(), canGoBack: jest.fn(() => true) },
  useLocalSearchParams: jest.fn(() => ({})),
  // The focus effect (hardware back while focused) runs only where a test calls it.
  useFocusEffect: jest.fn(),
  // The stack's events: `transitionStart` tells the content its screen is being shown.
  useNavigation: jest.fn(() => ({ addListener: jest.fn(() => jest.fn()) })),
  useIsFocused: jest.fn(() => true),
}));
jest.mock("@/components/ui", () => ({
  ...jest.requireActual("@/components/ui"),
  moveAccessibilityFocus: jest.fn(),
}));
jest.mock("expo-status-bar", () => ({
  StatusBar: jest.fn(() => null),
  useVerticalBarEdgeIOS: () => null,
}));
jest.mock("react-native-reanimated", () => {
  const actual =
    jest.requireActual<typeof import("react-native-reanimated")>("react-native-reanimated");
  return { __esModule: true, ...actual, useReducedMotion: jest.fn(() => false) };
});
jest.mock(
  "react-native-safe-area-context",
  () => jest.requireActual("react-native-safe-area-context/jest/mock").default,
);

const customer = () => screen.getByRole("radio", { name: "I need help at home" });
const pro = () => screen.getByRole("radio", { name: "I'm a pro" });
const next = () => screen.getByRole("button", { name: "Continue" });

const LAYOUT = { nativeEvent: { layout: { x: 0, y: 0, width: 320, height: 600 } } };
type Animated = { opacity?: number; transform?: { translateY: number }[] };
const animated = (testID: string): Animated =>
  (screen.getByTestId(testID).props.jestAnimatedStyle as { value: Animated }).value;
const rootOpacity = () => animated("role-root").opacity;
const slide = () => animated("role-content").transform?.[0].translateY;
const backdrop = () => screen.getByTestId("system-bar-backdrop").props.className as string;
/** The style the screen's StatusBar was last rendered with ("light" icons or "dark"). */
const statusBarStyle = () =>
  (jest.mocked(StatusBar).mock.calls.at(-1)?.[0] as { style?: string } | undefined)?.style;

/** Runs the focus effect Role registered, as the navigator does on focus; returns its blur. */
const focus = () => {
  const [effect] = jest.mocked(useFocusEffect).mock.calls.at(-1) as [() => (() => void) | void];
  return effect();
};

let handoff: PanelHandoff;

describe("RoleScreen", () => {
  beforeEach(() => {
    handoff = createPanelHandoff();
    jest.mocked(router.push).mockClear();
    jest.mocked(router.back).mockClear();
    jest.mocked(useLocalSearchParams).mockReturnValue({});
    jest.mocked(useReducedMotion).mockReturnValue(false);
    jest.mocked(useIsFocused).mockReturnValue(true);
    jest.mocked(StatusBar).mockClear();
  });

  it("continue is disabled until a role is chosen, then carries it to sign-up", async () => {
    await renderInSafeArea(<RoleScreen />, handoff);

    expect(next().props.accessibilityState).toMatchObject({ disabled: true });
    await fireEvent.press(next());
    expect(router.push).not.toHaveBeenCalled();

    await fireEvent.press(pro());
    expect(next().props.accessibilityState).toMatchObject({ disabled: false });
    await fireEvent.press(next());

    expect(router.push).toHaveBeenCalledWith({
      pathname: "/(auth)/sign-up",
      params: { role: "pro" },
    });
  });

  it("radio semantics: a radiogroup with one checked card at a time", async () => {
    await renderInSafeArea(<RoleScreen />, handoff);

    expect(screen.getByTestId("role-options").props.accessibilityRole).toBe("radiogroup");
    expect(customer().props.accessibilityState).toMatchObject({ checked: false });
    expect(pro().props.accessibilityState).toMatchObject({ checked: false });

    await fireEvent.press(customer());
    expect(customer().props.accessibilityState).toMatchObject({ checked: true });
    expect(pro().props.accessibilityState).toMatchObject({ checked: false });

    await fireEvent.press(pro());
    expect(customer().props.accessibilityState).toMatchObject({ checked: false });
    expect(pro().props.accessibilityState).toMatchObject({ checked: true });
  });

  it("back returns to the previous step", async () => {
    await renderInSafeArea(<RoleScreen />, handoff);

    await fireEvent.press(screen.getByRole("button", { name: "Back" }));

    expect(router.back).toHaveBeenCalledTimes(1);
  });

  describe("reached from Welcome's panel", () => {
    const { transitionMs } = tokens.motion;
    let listeners: Record<string, (event: { data: { closing: boolean } }) => void>;
    /** The stack shows the screen (`transitionStart` comes with the native will-appear). */
    const appear = () => act(async () => listeners.transitionStart({ data: { closing: false } }));
    const layOut = () =>
      act(async () => fireEvent(screen.getByTestId("role-content"), "layout", LAYOUT));
    const advance = (ms: number) => act(async () => jest.advanceTimersByTime(ms));
    /** Ready and the panel settled: the content is in. */
    const enterFully = async () => {
      await layOut();
      await appear();
      await advance(transitionMs * 2);
    };

    beforeEach(() => {
      jest.useFakeTimers();
      jest.mocked(useLocalSearchParams).mockReturnValue({ from: "welcome" });
      handoff.store.setState({ phase: "risen", bar: "light" });
      listeners = {};
      jest.mocked(useNavigation).mockReturnValue({
        addListener: jest.fn((type: string, listener: (typeof listeners)[string]) => {
          listeners[type] = listener;
          return jest.fn();
        }),
      } as never);
    });
    afterEach(() => {
      jest.useRealTimers();
      jest.restoreAllMocks();
    });

    it("enters once laid out, on screen and the panel risen; then focus moves to the title", async () => {
      jest.mocked(moveAccessibilityFocus).mockClear();
      await renderInSafeArea(<RoleScreen />, handoff);
      expect(rootOpacity()).toBe(0); // see-through over the covered panel

      await layOut();
      await appear();
      await advance(transitionMs / 2);
      expect(rootOpacity()).toBeGreaterThan(0);
      expect(rootOpacity()).toBeLessThan(1);
      expect(slide()).toBeGreaterThan(0); // and slides up into place

      await advance(transitionMs);
      expect(rootOpacity()).toBe(1);
      expect(slide()).toBe(0);
      expect(moveAccessibilityFocus).toHaveBeenCalledTimes(1);
      expect(jest.mocked(moveAccessibilityFocus).mock.calls[0][0]).toBeTruthy(); // the title node
    });

    it("ready early (on screen while the panel still rises): waits, then enters as it settles", async () => {
      handoff.store.setState({ phase: "rising" });
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await appear();
      await advance(transitionMs * 3);
      expect(rootOpacity()).toBe(0);

      await act(async () => handoff.store.setState({ phase: "risen" }));
      await advance(transitionMs / 2);
      expect(rootOpacity()).toBeGreaterThan(0);
      await advance(transitionMs);
      expect(rootOpacity()).toBe(1);
    });

    it("late (the panel settled first): the covered panel holds until it is shown and laid out", async () => {
      await renderInSafeArea(<RoleScreen />, handoff);
      await appear();
      await advance(transitionMs * 3);
      expect(rootOpacity()).toBe(0);

      await layOut();
      await advance(transitionMs * 2);
      expect(rootOpacity()).toBe(1);
    });

    it("never fades before the native screen is shown: a layout alone (prefetched) waits", async () => {
      jest.mocked(useIsFocused).mockReturnValue(false); // prefetched, not pushed
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await advance(transitionMs * 5);
      expect(rootOpacity()).toBe(0);

      await act(async () => listeners.transitionStart({ data: { closing: true } })); // not ours
      await advance(transitionMs * 2);
      expect(rootOpacity()).toBe(0);
    });

    it("until its content is in, the status bar follows the panel's; then the page's", async () => {
      handoff.store.setState({ phase: "rising", bar: "hero" });
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await appear();
      expect(statusBarStyle()).toBe("light"); // the hero's light icons, mirrored

      await act(async () => handoff.store.setState({ bar: "light" })); // the panel covers it
      expect(statusBarStyle()).toBe("dark");
      await act(async () => handoff.store.setState({ phase: "risen" }));
      await advance(transitionMs * 2);
      expect(statusBarStyle()).toBe("dark");
      expect(backdrop()).toContain("bg-gray-50"); // the page never took the hero's navy
    });

    it("shown again (back from sign-up), it neither re-enters nor re-announces", async () => {
      jest.mocked(moveAccessibilityFocus).mockClear();
      await renderInSafeArea(<RoleScreen />, handoff);
      await enterFully();
      await appear();
      await advance(transitionMs * 2);
      expect(rootOpacity()).toBe(1);
      expect(moveAccessibilityFocus).toHaveBeenCalledTimes(1);
    });

    it("back fades the screen out over the still-covered panel before it pops", async () => {
      await renderInSafeArea(<RoleScreen />, handoff);
      await enterFully();

      await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
      expect(router.back).not.toHaveBeenCalled();
      await advance(transitionMs / 2);
      expect(rootOpacity()).toBeLessThan(1);

      await advance(transitionMs);
      expect(rootOpacity()).toBe(0);
      expect(router.back).toHaveBeenCalledTimes(1);
    });

    it("Android's hardware back runs the same exit, only while Role is the focused screen", async () => {
      const remove = jest.fn();
      const add = jest
        .spyOn(BackHandler, "addEventListener")
        .mockImplementation(() => ({ remove }));
      await renderInSafeArea(<RoleScreen />, handoff);
      await enterFully();

      let blur: (() => void) | void = undefined;
      await act(async () => {
        blur = focus();
      });
      expect(add).toHaveBeenCalledWith("hardwareBackPress", expect.any(Function));
      const onBack = add.mock.calls[0][1] as () => boolean;
      let handled = false;
      await act(async () => {
        handled = onBack();
      });
      expect(handled).toBe(true);
      expect(router.back).not.toHaveBeenCalled();
      await advance(transitionMs * 1.5);
      expect(router.back).toHaveBeenCalledTimes(1);

      // Sign-up pushed on top blurs Role: its listener goes, so sign-up's back is sign-up's.
      await act(async () => (blur as unknown as () => void)());
      expect(remove).toHaveBeenCalledTimes(1);
      add.mockRestore();
    });

    it("takes no taps before its content is in, nor while it leaves", async () => {
      await renderInSafeArea(<RoleScreen />, handoff);
      expect(screen.getByTestId("role-root").props.pointerEvents).toBe("none");
      await enterFully();
      expect(screen.getByTestId("role-root").props.pointerEvents).toBe("auto");

      await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
      expect(screen.getByTestId("role-root").props.pointerEvents).toBe("none");
      await act(async () => fireEvent.press(pro()));
      expect(pro().props.accessibilityState).toMatchObject({ checked: false });
    });

    it("fades as one layer (Android composites a fading view's children apart)", async () => {
      await renderInSafeArea(<RoleScreen />, handoff);
      expect(screen.getByTestId("role-root").props.needsOffscreenAlphaCompositing).toBe(true);
    });

    it("under Reduce Motion it only fades, a crossfade over Welcome: no slide", async () => {
      jest.mocked(useReducedMotion).mockReturnValue(true);
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await appear();
      await advance(transitionMs / 2);
      expect(rootOpacity()).toBeGreaterThan(0);
      expect(rootOpacity()).toBeLessThan(1);
      expect(slide()).toBe(0);
    });

    it("while prefetched (not focused) it sets no status bar, so it cannot override the shown screen", async () => {
      jest.mocked(useIsFocused).mockReturnValue(false);
      await renderInSafeArea(<RoleScreen />, handoff);
      expect(StatusBar).not.toHaveBeenCalled();

      jest.mocked(useIsFocused).mockReturnValue(true);
      await renderInSafeArea(<RoleScreen />, handoff);
      expect(StatusBar).toHaveBeenCalled();
    });

    it("under Reduce Motion the page keeps its color through the exit (no navy page fading out)", async () => {
      jest.mocked(useReducedMotion).mockReturnValue(true);
      handoff.store.setState({ phase: "risen", bar: "hero" }); // no rise: the hero's bar
      await renderInSafeArea(<RoleScreen />, handoff);
      await enterFully();
      expect(backdrop()).toContain("bg-gray-50");

      await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
      await advance(transitionMs / 2);
      expect(rootOpacity()).toBeLessThan(1);
      expect(backdrop()).toContain("bg-gray-50");
      // Faded out, iOS still shows its own card (the page's color): the page's bar.
      await advance(transitionMs);
      expect(rootOpacity()).toBe(0);
      expect(statusBarStyle()).toBe("dark");
    });

    it("a back pressed during the rise is not undone when the panel settles", async () => {
      const add = jest.spyOn(BackHandler, "addEventListener").mockImplementation(() => ({
        remove: jest.fn(),
      }));
      handoff.store.setState({ phase: "rising" });
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await appear();
      await act(async () => {
        focus();
      });
      const onBack = add.mock.calls[0][1] as () => boolean;
      await act(async () => {
        onBack();
      });

      await act(async () => handoff.store.setState({ phase: "risen" })); // mid-exit
      await advance(transitionMs * 2);
      expect(rootOpacity()).toBe(0);
      expect(router.back).toHaveBeenCalledTimes(1);
      add.mockRestore();
    });

    it("pushed but never reported shown by the stack: enters after one more rise, not before", async () => {
      const { panelRiseMs } = tokens.motion;
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await advance(panelRiseMs - 1);
      expect(rootOpacity()).toBe(0);
      await advance(1 + transitionMs * 2);
      expect(rootOpacity()).toBe(1);
    });

    it("prefetched (not focused), it waits for the stack however long it takes", async () => {
      jest.mocked(useIsFocused).mockReturnValue(false);
      const { panelRiseMs } = tokens.motion;
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await advance(panelRiseMs * 5);
      expect(rootOpacity()).toBe(0);
    });

    it("Android: it rides the rising panel, its content showing over the rise's second half", async () => {
      jest.replaceProperty(Platform, "OS", "android");
      const { xl } = tokens.radius;
      const TRAVEL = 464;
      handoff.travel.value = TRAVEL;
      handoff.progress.value = 0.25;
      handoff.store.setState({ phase: "rising", bar: "hero" });
      await renderInSafeArea(<RoleScreen />, handoff);
      await layOut();
      await appear();
      await advance(transitionMs * 2); // on screen and ready, under the rising panel
      type Riding = {
        opacity: number;
        transform: { translateY: number }[];
        borderTopLeftRadius: number;
      };
      const root = () =>
        (screen.getByTestId("role-root").props.jestAnimatedStyle as { value: Riding }).value;

      // Its top edge is the panel's; Welcome's actions are still fading: nothing of it shows yet.
      expect(root().transform[0].translateY).toBeCloseTo(TRAVEL * 0.75, 5);
      expect(root().borderTopLeftRadius).toBeCloseTo(xl * 0.75, 5);
      expect(root().opacity).toBe(0);
      expect(statusBarStyle()).toBe("light"); // the bar is still the panel's
      expect(backdrop()).toContain("bg-gray-50"); // but the page riding the panel is the page

      await act(async () => {
        handoff.progress.value = 0.75;
      });
      expect(root().opacity).toBeCloseTo(0.5, 5);
      expect(root().transform[0].translateY).toBeCloseTo(TRAVEL * 0.25, 5);

      await act(async () => {
        handoff.progress.value = 1;
        handoff.store.setState({ phase: "risen", bar: "light" });
      });
      expect(root().opacity).toBe(1);
      expect(root().transform[0].translateY).toBe(0);
      expect(root().borderTopLeftRadius).toBe(0);
      expect(statusBarStyle()).toBe("dark");
    });

    it("reached any other way, the screen is simply there", async () => {
      jest.mocked(useLocalSearchParams).mockReturnValue({});
      await renderInSafeArea(<RoleScreen />, handoff);
      expect(rootOpacity()).toBe(1);
      expect(backdrop()).toContain("bg-gray-50");
      await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
      expect(router.back).toHaveBeenCalledTimes(1); // at once
    });

    // #193: nothing may leave the focused screen an invisible page on top, taking Welcome's taps.
    describe("never an invisible page on top (#193)", () => {
      const { handoffMaxMs } = tokens.motion;
      const pointerEvents = () => screen.getByTestId("role-root").props.pointerEvents as string;
      type Riding = { opacity: number; transform: { translateY: number }[] };
      const root = () =>
        (screen.getByTestId("role-root").props.jestAnimatedStyle as { value: Riding }).value;
      beforeEach(() => {
        jest.replaceProperty(Platform, "OS", "android");
        handoff.travel.value = 464;
        handoff.progress.value = 1;
      });

      it("Android: the panel lowered under it (a late push), it stops riding and shows on its own", async () => {
        await renderInSafeArea(<RoleScreen />, handoff);
        await enterFully();
        expect(root().opacity).toBe(1);

        // Welcome took the queued push for one that did nothing and lowered the panel: the
        // phase goes first, and the page, still on the covering panel, shows no dip.
        await act(async () => handoff.store.setState({ phase: "idle", bar: "hero" }));
        expect(root().opacity).toBe(1);
        await act(async () => {
          handoff.progress.value = 0;
        });
        await advance(transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(root().transform[0].translateY).toBe(0);
        expect(pointerEvents()).toBe("auto");
      });

      it("Android: pushed after the panel went back down, it fades in on its own", async () => {
        handoff.progress.value = 0;
        handoff.store.setState({ phase: "idle", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await enterFully();
        expect(root().opacity).toBe(1);
        expect(root().transform[0].translateY).toBe(0);
        expect(pointerEvents()).toBe("auto");
      });

      it.each(["android", "ios"] as const)(
        "%s: focused, it is in within motion.handoffMaxMs, whatever the panel and the stack report",
        async (os) => {
          jest.replaceProperty(Platform, "OS", os);
          handoff.progress.value = 0.3; // a rise that never finishes
          handoff.store.setState({ phase: "rising", bar: "hero" });
          await renderInSafeArea(<RoleScreen />, handoff); // and the stack never says it is shown
          await advance(handoffMaxMs - 1);
          expect(root().opacity).toBe(0);
          expect(pointerEvents()).toBe("none");
          expect(statusBarStyle()).toBe("light"); // the hero's icons: it still shows at the top

          await advance(1 + transitionMs * 2);
          expect(root().opacity).toBe(1);
          expect(pointerEvents()).toBe("auto");
          // The page covers the bar now, though the phase still says the panel is rising.
          expect(statusBarStyle()).toBe("dark");
        },
      );

      it("Android: entered on a rise that then stalls, it is in on its own within motion.handoffMaxMs", async () => {
        jest.mocked(moveAccessibilityFocus).mockClear();
        handoff.progress.value = 0.3; // under Welcome's fading actions: nothing of it shows
        handoff.store.setState({ phase: "rising", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await appear(); // its content fades in on the panel, which then never rises further
        await advance(handoffMaxMs - 1);
        expect(root().opacity).toBe(0);
        expect(pointerEvents()).toBe("none"); // riding a rising panel: no taps while invisible

        await advance(1 + transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(root().transform[0].translateY).toBe(0);
        expect(pointerEvents()).toBe("auto");
        expect(statusBarStyle()).toBe("dark");
        expect(moveAccessibilityFocus).toHaveBeenCalledTimes(1); // entered and announced once
      });

      it("Android: in on a panel still rising when the bound expires, it glides off it (no jump)", async () => {
        const TRAVEL = 464;
        handoff.progress.value = 0.75; // a slow rise, its content half shown
        handoff.store.setState({ phase: "rising", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await appear();
        await advance(handoffMaxMs);
        expect(root().opacity).toBeCloseTo(0.5, 1); // where the panel had it: no jump
        expect(root().transform[0].translateY).toBeCloseTo(TRAVEL * 0.25, 0);

        await advance(transitionMs / 2);
        expect(root().opacity).toBeGreaterThan(0.5);
        expect(root().transform[0].translateY).toBeGreaterThan(0);
        expect(root().transform[0].translateY).toBeLessThan(TRAVEL * 0.25);
        await advance(transitionMs);
        expect(root().opacity).toBe(1);
        expect(root().transform[0].translateY).toBe(0);
        expect(statusBarStyle()).toBe("dark");
      });

      it("Android: the panel going down under content half shown, it glides off it (no dip)", async () => {
        handoff.progress.value = 0.75;
        handoff.store.setState({ phase: "rising", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await appear();
        await advance(transitionMs * 2);
        expect(root().opacity).toBeCloseTo(0.5, 5);

        await act(async () => {
          handoff.store.setState({ phase: "idle", bar: "hero" });
          handoff.progress.value = 0; // the panel no longer under it
        });
        expect(root().opacity).toBeGreaterThanOrEqual(0.49); // where it was, not with the panel
        await advance(transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(root().transform[0].translateY).toBe(0);
        expect(pointerEvents()).toBe("auto");
      });

      it("Android under Reduce Motion: faded out over Welcome's hero, the bar is the hero's", async () => {
        jest.mocked(useReducedMotion).mockReturnValue(true);
        handoff.progress.value = 0; // no rise: the phase is risen, the panel at rest
        handoff.store.setState({ phase: "risen", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await enterFully();
        expect(statusBarStyle()).toBe("dark");

        await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
        await advance(transitionMs / 2);
        expect(statusBarStyle()).toBe("dark"); // the page still shows, with its color
        await advance(transitionMs);
        expect(root().opacity).toBe(0);
        expect(statusBarStyle()).toBe("light");
      });

      it("Android: shown by the stack before it is focused, on a stalled rise: the bound still holds", async () => {
        let isFocused = false;
        jest.mocked(useIsFocused).mockImplementation(() => isFocused);
        handoff.progress.value = 0.3;
        handoff.store.setState({ phase: "rising", bar: "hero" });
        const view = await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await appear(); // `transitionStart` ahead of the focus change: its content fades in on the panel
        isFocused = true;
        await view.rerender(inSafeArea(<RoleScreen />, handoff));
        await advance(handoffMaxMs - 1);
        expect(root().opacity).toBe(0);

        await advance(1 + transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(pointerEvents()).toBe("auto");
      });

      it("Android: the panel lowered during an exit that never lands, it comes back on its own", async () => {
        await renderInSafeArea(<RoleScreen />, handoff);
        await enterFully();
        await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
        await advance(transitionMs * 1.5);
        expect(router.back).toHaveBeenCalledTimes(1);

        await act(async () => {
          handoff.store.setState({ phase: "idle", bar: "hero" });
          handoff.progress.value = 0;
        });
        expect(root().opacity).toBe(0);
        expect(pointerEvents()).toBe("none");
        expect(statusBarStyle()).toBe("light"); // faded out over Welcome's hero: its icons

        await advance(handoffMaxMs + transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(root().transform[0].translateY).toBe(0);
        expect(pointerEvents()).toBe("auto");
        expect(statusBarStyle()).toBe("dark");
      });

      it("an exit that never lands, blurred when its bound expires: back once focused again", async () => {
        let isFocused = true;
        jest.mocked(useIsFocused).mockImplementation(() => isFocused);
        const add = jest.spyOn(BackHandler, "addEventListener").mockImplementation(() => ({
          remove: jest.fn(),
        }));
        const view = await renderInSafeArea(<RoleScreen />, handoff);
        const setFocused = async (value: boolean) => {
          isFocused = value;
          await view.rerender(inSafeArea(<RoleScreen />, handoff));
        };
        await enterFully();
        await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
        await advance(transitionMs * 1.5);
        expect(router.back).toHaveBeenCalledTimes(1);

        await setFocused(false);
        await advance(handoffMaxMs * 2); // the exit's bound expires while it is not shown
        expect(root().opacity).toBe(0); // under the focused screen, it is left alone

        await setFocused(true);
        await advance(transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(pointerEvents()).toBe("auto");
        expect(statusBarStyle()).toBe("dark");

        // And it leaves again: the hardware back is not swallowed by the earlier exit.
        await act(async () => {
          focus();
        });
        const onBack = add.mock.calls.at(-1)?.[1] as () => boolean;
        await act(async () => {
          onBack();
        });
        await advance(transitionMs * 1.5);
        expect(router.back).toHaveBeenCalledTimes(2);
        add.mockRestore();
      });

      it("an exit whose navigation never takes it away fades back in after motion.handoffMaxMs", async () => {
        await renderInSafeArea(<RoleScreen />, handoff);
        await enterFully();
        await act(async () => fireEvent.press(screen.getByRole("button", { name: "Back" })));
        await advance(transitionMs * 1.5);
        expect(router.back).toHaveBeenCalledTimes(1);
        expect(root().opacity).toBe(0);
        expect(pointerEvents()).toBe("none"); // still leaving: no taps while invisible

        await advance(handoffMaxMs);
        await advance(transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(pointerEvents()).toBe("auto");
      });

      it("Android: prefetched while the panel rests, it still rides the rise that brings it", async () => {
        let isFocused = false;
        jest.mocked(useIsFocused).mockImplementation(() => isFocused);
        handoff.progress.value = 0;
        handoff.store.setState({ phase: "idle", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await act(async () => handoff.store.setState({ phase: "idle", bar: "hero" }));

        isFocused = true; // pushed as the rise starts
        await act(async () => {
          handoff.progress.value = 0.25;
          handoff.store.setState({ phase: "rising" });
        });
        await appear();
        await advance(transitionMs * 2);
        expect(root().transform[0].translateY).toBeCloseTo(464 * 0.75, 5);
        expect(root().opacity).toBe(0); // on the panel, under Welcome's fading actions
      });

      it("a back during the rise whose navigation never lands: back in, and taking taps", async () => {
        const add = jest.spyOn(BackHandler, "addEventListener").mockImplementation(() => ({
          remove: jest.fn(),
        }));
        handoff.store.setState({ phase: "rising" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await act(async () => {
          focus();
        });
        const onBack = add.mock.calls[0][1] as () => boolean;
        await act(async () => {
          onBack(); // before the content entered
        });
        await advance(transitionMs * 1.5);
        expect(router.back).toHaveBeenCalledTimes(1);

        await advance(handoffMaxMs + transitionMs * 2);
        expect(root().opacity).toBe(1);
        expect(pointerEvents()).toBe("auto");
        add.mockRestore();
      });

      it("a prefetched screen (not focused) is left alone however long it waits", async () => {
        jest.mocked(useIsFocused).mockReturnValue(false);
        handoff.store.setState({ phase: "idle", bar: "hero" });
        await renderInSafeArea(<RoleScreen />, handoff);
        await layOut();
        await advance(handoffMaxMs * 3);
        expect(root().opacity).toBe(0);
      });
    });
  });
});
