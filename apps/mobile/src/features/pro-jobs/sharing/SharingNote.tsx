import { useCallback, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { Platform } from "react-native";

import { announce } from "@/components/ui";
import { RetryNotice } from "@/features/opportunities/RetryNotice";
import { useGuardedPush } from "@/features/quotes/navigation";

import { hasEnded, otherChoices, sharedJobId, subscribeSharing, unshare } from "./sender";

/** Shared now, not shared, or past sharing for good (the API refused the job). */
type Sharing = "on" | "off" | "over";

/**
 * On the way (#352, #841): one calm line that says whether the customer sees the pro coming, and
 * the one thing to do about it, in the same place either way.
 *
 * - Not shared: "Share location" opens the explanation (`/jobs/[id]/share-location`). That screen
 *   is the only way to share: nothing is asked or recorded here, whatever the permission already
 *   allows (a grant made for check-in included).
 * - Shared: "Stop sharing" ends it at once (`unshare`), before arriving and for as long as the
 *   pro likes: the line turns back into the first one, whose button shares again. A stop is for
 *   every job the pro chose to share, so with another one on the way the line says so first.
 *
 * The job itself goes on either way. A job the API refused (cancelled or checked in elsewhere)
 * has no line: nothing could share it, and the screen catches up on its next read.
 */
export function SharingNote({ jobId, name }: { jobId: string; name: string }) {
  const { t } = useTranslation();
  const push = useGuardedPush();
  const sharing = useSyncExternalStore(
    subscribeSharing,
    useCallback(
      (): Sharing => (hasEnded(jobId) ? "over" : sharedJobId() === jobId ? "on" : "off"),
      [jobId],
    ),
  );
  const others = useSyncExternalStore(
    subscribeSharing,
    useCallback(() => otherChoices(jobId), [jobId]),
  );
  if (sharing === "over") return null;

  const notShared = t("proJobs.sharing.note.message", { name });
  if (sharing === "on") {
    const shared = t("proJobs.sharing.note.shared", { name });
    return (
      <RetryNotice
        message={
          others > 0 ? `${shared} ${t("proJobs.sharing.note.others", { count: others })}` : shared
        }
        action={t("proJobs.sharing.note.stop")}
        onRetry={() => {
          void unshare();
          // Android reads the line that takes this one's place (a live region); VoiceOver is told.
          if (Platform.OS === "ios") announce(notShared);
        }}
        testID="pro-job-sharing-on"
      />
    );
  }
  return (
    <RetryNotice
      message={notShared}
      action={t("proJobs.sharing.note.share")}
      onRetry={() => push({ pathname: "/jobs/[id]/share-location", params: { id: jobId } })}
      testID="pro-job-sharing-note"
    />
  );
}
