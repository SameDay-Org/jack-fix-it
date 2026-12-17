import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui";
import type { ProJob } from "@/features/pro-jobs/phase";
import { useGuardedPush } from "@/features/quotes/navigation";

import { mayCancel, proCancelHref } from "./api";

/**
 * "Cancel job" on the pro's job screen, while the job is scheduled or on the way (arrived
 * included), as the API allows. The same kit button, variant and size as "Message" above it, so
 * the two read as a pair; never the step's primary button in the dock. Past that the
 * API refuses (`cancel_not_allowed`), and the action is left out.
 */
export function ProCancelEntry({ job }: { job: Pick<ProJob, "id" | "status"> }) {
  const { t } = useTranslation();
  const push = useGuardedPush();
  if (!mayCancel(job.status)) return null;
  return (
    <Button
      variant="secondary"
      label={t("cancellation.entry")}
      onPress={() => push(proCancelHref(job.id))}
      testID="pro-job-cancel"
    />
  );
}
