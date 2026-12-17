import { Stack } from "expo-router";
import { View } from "react-native";

import { useSession } from "@/api";
import { PanelHandoffProvider, TermsGate } from "@/features/auth";
import { JobLiveActivity, liveActivitiesAvailable } from "@/features/jobs";
import { useOpenPushTaps, usePushRegistration } from "@/features/notifications";
import { LocationSharing, sharingConfig } from "@/features/pro-jobs/sharing";
// The options alone: the request barrel registers its draft with the session at import.
import { requestFlowOptions } from "@/features/request/rise";

// The tabs are always the first screen of the group, so a flow pushed over them (the phone steps,
// even when a sign-up lands straight on them; a request opened from a deep link) ends by popping
// back to a tab: the one it left, or Home after a cold start.
export const unstable_settings = { anchor: "(tabs)" };

/**
 * The signed-in group: the tab shell (D18) and the flows pushed over it. Its screens exist only
 * while a session is signed in, enforced here for all of them rather than screen by screen:
 * without one the layout renders the session shell in place of its stack, so from the first
 * commit of a sign-out, of a refresh the server rejected or of an expired session, no private
 * screen, value or control is in the tree. The gate's switch to
 * `(auth)` is the next commit, before that one is drawn (see `GroupStack`); the shell is what this
 * group holds in between, and under the stack's push while Welcome arrives.
 *
 * A category card on Home opens the request flow with the panel rise (the categories panel rises
 * into the flow's first step); the hand-off lives as long as the group, like `(auth)`'s.
 *
 * A tapped push opens here, once the signed-in app is up (`PushTaps`), and this device's push
 * token is kept registered for the signed-in account (`PushRegistration`, #334). A pro's location
 * is shared while on the way to a job, when the build turns sharing on (`LocationSharing`, #352).
 * A customer's ongoing job shows on the iPhone's lock screen, in builds with the module
 * (`JobLiveActivity`, #597).
 *
 * An account with a document in force to accept (`terms_required`, #673) gets the terms gate in
 * place of the stack: no app screen until it agrees or logs out. The route it was opened on (a
 * deep link) stays in the group's navigation state and opens once the stack mounts, and tapped
 * pushes wait the same way (`PushTaps` mounts with the stack). The work that draws no screen
 * (push registration, location sharing, the Live Activity) goes on meanwhile.
 */
export default function AppLayout() {
  const { status, user } = useSession();
  if (status !== "signedIn") return <SessionShell />;
  return (
    <PanelHandoffProvider>
      <PushRegistration />
      {sharingConfig.enabled ? <LocationSharing /> : null}
      {liveActivitiesAvailable ? <JobLiveActivity /> : null}
      {user?.terms_required ? (
        <TermsGate />
      ) : (
        <>
          <PushTaps />
          <Stack screenOptions={{ headerShown: false }}>
            <Stack.Screen name="request/(flow)" options={requestFlowOptions} />
            {/* A request's photos full screen for the pro, over the request (as a job's photos). */}
            <Stack.Screen
              name="opportunities/[id]/photos"
              options={{ presentation: "fullScreenModal" }}
            />
          </Stack>
        </>
      )}
    </PanelHandoffProvider>
  );
}

/** Opens tapped pushes for the signed-in account; draws nothing. */
function PushTaps() {
  useOpenPushTaps();
  return null;
}

/** Registers this device's push token for the signed-in account; draws nothing. */
function PushRegistration() {
  usePushRegistration();
  return null;
}

/** The brand surface alone: no user data, no controls, and nothing for accessibility to reach. */
function SessionShell() {
  return (
    <View
      className="flex-1 bg-navy-900"
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      testID="session-shell"
    />
  );
}
