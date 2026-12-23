import "../global.css";
import "@/i18n";
// Stripe's saved customer sign-in is reset at every sign-out, even before any payment screen loads.
import "@/features/payments/sheetCustomer";
// The pro's location task (#352) is defined before any screen, so a fix the system delivers finds it.
import "@/features/pro-jobs/sharing/sender";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import * as SplashScreen from "expo-splash-screen";
import { useEffect, useState } from "react";
import { LogBox } from "react-native";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { attachQueryClient, restoreSession } from "@/api";
import { AccountLanguage } from "@/features/account";
import { LaunchShell } from "@/features/launch";
import { listenForPushTaps } from "@/features/notifications/listen";
import {
  armPushTokenRemoval,
  releasePushTokensLeftBehind,
} from "@/features/notifications/pushToken";

// The native splash (plain navy, app.config.ts) stays up until the launch intro's first frame is
// final, so the handoff is one navy surface into the next; nothing flashes in between. LaunchShell
// releases it on every path, at the latest at motion.launchMaxMs.
void SplashScreen.preventAutoHideAsync();

// Dev builds only (LogBox is a no-op in release): NativeWind's css-interop registers every React
// Native component at start-up, which trips RN 0.88's ImageBackground deprecation warning; the
// LogBox bar it opens would sit over the bottom of the launch intro. Not ours to fix.
if (__DEV__) LogBox.ignoreLogs(["ImageBackground is deprecated"]);

// The status bar is owned per screen by `Screen` (src/components/ui); the root mounts none.
export default function RootLayout() {
  const [queryClient] = useState(() => new QueryClient());

  // Once per app start: the session clears this cache on sign-out, and rebuilds itself from the
  // stored refresh token. SessionGate routes by the resulting status, under the intro.
  useEffect(() => {
    attachQueryClient(queryClient);
    // Before the restore: a logout the app was killed in the middle of is finished there, and it
    // takes this device's push token off the account first, as every logout does (#768).
    armPushTokenRemoval();
    // Then, once the restore has settled the session, what an account that left may still hold
    // comes off without a session (#769): a logout the restore finishes leaves its mark too.
    void restoreSession().finally(() => void releasePushTokensLeftBehind());
  }, [queryClient]);

  // From the first commit, before the session is known: the push that launched the app, then every
  // tap while it runs. The signed-in app opens them (`useOpenPushTaps`).
  useEffect(() => listenForPushTaps(), []);

  return (
    <GestureHandlerRootView style={{ flex: 1 }}>
      <SafeAreaProvider>
        <QueryClientProvider client={queryClient}>
          {/* Ahead of the screens: the account's saved language is set before they are drawn. */}
          <AccountLanguage />
          <LaunchShell />
        </QueryClientProvider>
      </SafeAreaProvider>
    </GestureHandlerRootView>
  );
}
