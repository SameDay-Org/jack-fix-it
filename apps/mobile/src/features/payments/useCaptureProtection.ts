import { useFocusEffect } from "expo-router";
import { allowScreenCaptureAsync, preventScreenCaptureAsync } from "expo-screen-capture";
import { useCallback } from "react";

import { reportFailure } from "@/features/notifications/report";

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

/**
 * Keeps a money screen out of screenshots and screen recordings while it is focused (#487).
 * - Android: the window's FLAG_SECURE, which also blanks the app's card in Recents.
 * - iOS 13+: screenshots and recordings capture it blank. The app switcher's snapshot is not
 *   covered.
 *
 * Released on blur and on unmount, so the next screen is never blocked by this one. Each screen
 * holds its own `key`, and capture comes back only once every key is released: a protected sheet
 * over a protected screen stays protected whichever of the two moves first. With `active` false
 * (a panel with no payment due) nothing is held.
 */
export function useCaptureProtection(key: string, active = true): void {
  useFocusEffect(
    useCallback(() => {
      if (!active) return;
      void prevent(key);
      return () => {
        void allow(key);
      };
    }, [active, key]),
  );
}
