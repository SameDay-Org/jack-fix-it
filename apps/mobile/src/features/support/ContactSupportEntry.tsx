import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui";
import { jobPhase, type CustomerJob, type JobPhase } from "@/features/jobs/phase";
import { useGuardedPush } from "@/features/quotes/navigation";

import { contactAboutHref } from "./api";

/** While the job is under way: booked, on the way, checked in or working. */
const UNDER_WAY: ReadonlySet<JobPhase> = new Set(["scheduled", "onTheWay", "arrived", "working"]);

type ContactSupportEntryProps = {
  job: CustomerJob;
  /** The customer's request the job belongs to: the form opens about it. */
  requestId: string;
};

/**
 * "Contact support" on the customer's job screen, among the job's actions: the same kit button,
 * variant and size as "Message" above it. It opens Talk to John about this job (its request's
 * code shown, the job chosen). Left out once the job is finished (the pro marked it done),
 * confirmed, reported (a report has its own thread with the team) or cancelled: Help still leads
 * to the same form.
 */
export function ContactSupportEntry({ job, requestId }: ContactSupportEntryProps) {
  const { t } = useTranslation();
  const push = useGuardedPush();
  if (!UNDER_WAY.has(jobPhase(job))) return null;
  return (
    <Button
      variant="secondary"
      label={t("support.entry")}
      onPress={() => push(contactAboutHref(requestId))}
      testID="job-contact-support"
    />
  );
}
