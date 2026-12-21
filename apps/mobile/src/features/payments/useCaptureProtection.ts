import { useFocusEffect } from "expo-router";
import {
  allowScreenCaptureAsync,
  disableAppSwitcherProtectionAsync,
  enableAppSwitcherProtectionAsync,
  preventScreenCaptureAsync,
} from "expo-screen-capture";
import { useCallback, useId } from "react";
import { Platform } from "react-native";

import { reportFailure } from "@/features/notifications/report";

/**
 * How strongly the iOS app switcher's snapshot of a money screen is blurred, from 0 (none) to 1
 * (the system's full light blur). The library's default, 0.5, can leave a screen's large figures
 * (the Earnings totals) legible; 0.8 keeps the screen's shape and hides its text.
 */
const APP_SWITCHER_BLUR = 0.8;

/**
 * The keys of the protected screens in front, for the iOS app switcher blur. The native module has
 * one switch for the whole app (turning it on twice registers its observers twice), so it goes on
 * when the first key is held and off when the last is released. Each native call is made when the
 * set changes, never after an await, so the calls run in the order of the focus changes: a late
 * completion cannot leave the blur on behind an unprotected screen or take it off a protected one.
 */
const switcherKeys = new Set<string>();

async function prevent(key: string): Promise<void> {
  try {
    await preventScreenCaptureAsync(key);
  } catch (error) {
    reportFailure("Screen capture block failed", error);
  }
}

async function allow(key: string): Promise<void> {
  try {
    await allowScreenCaptureAsync(key);
  } catch (error) {
    reportFailure("Screen capture release failed", error);
  }
}

// `call` runs before the first await, so the native call is made in the caller's turn.
async function switcherCall(call: () => Promise<void>, failure: string): Promise<void> {
  try {
    await call();
  } catch (error) {
    reportFailure(failure, error);
  }
}

function holdSwitcher(key: string): void {
  if (Platform.OS !== "ios") return; // Android's Recents card is already blank (FLAG_SECURE)
  const first = switcherKeys.size === 0;
  switcherKeys.add(key);
  if (first) {
    void switcherCall(
      () => enableAppSwitcherProtectionAsync(APP_SWITCHER_BLUR),
      "App switcher blur failed",
    );
  }
}

function releaseSwitcher(key: string): void {
  if (!switcherKeys.delete(key) || switcherKeys.size > 0) return;
  void switcherCall(() => disableAppSwitcherProtectionAsync(), "App switcher blur release failed");
}

/**
 * Keeps a money screen out of screenshots, screen recordings and the app switcher while it is
 * focused (#487).
 * - Android: the window's FLAG_SECURE, which also blanks the app's card in Recents.
 * - iOS 13+: screenshots and recordings capture it blank, and the app switcher's snapshot is
 *   blurred. The blur covers the app whenever it is inactive with such a screen in front (the
 *   switcher, Control Center, a call), and comes off when it is active again.
 *
 * Released on blur and on unmount (a sign-out unmounts the signed-in screens), so the next screen
 * is never blocked by this one. Each mounted screen holds its own key, `<key>#<instance>`, and
 * capture comes back only once every key is released: a protected sheet over a protected screen
 * stays protected whichever of the two moves first, and so do two stacked instances of one screen
 * (#801), whichever order the router focuses and blurs them in. With `active` false (a panel with
 * no payment due) nothing is held.
 */
export function useCaptureProtection(key: string, active = true): void {
  const held = `${key}#${useId()}`;
  useFocusEffect(
    useCallback(() => {
      if (!active) return;
      void prevent(held);
      holdSwitcher(held);
      return () => {
        void allow(held);
        releaseSwitcher(held);
      };
    }, [active, held]),
  );
}
