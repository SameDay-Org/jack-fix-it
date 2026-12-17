import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { TFunction } from "i18next";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";

import { isCurrentGeneration, sessionGeneration, useSession, useSessionGeneration } from "@/api";
import { useActiveJob } from "@/features/jobs";
import { customerJobQueryOptions } from "@/features/jobs/api";
import type { CustomerJob } from "@/features/jobs/phase";
import { useProJobs } from "@/features/pro-jobs";
import { myRequestQueryOptions } from "@/features/quotes/useMyRequest";

import { sendFailureOf, sendTicket, type SendFailure, type Ticket } from "./api";
import {
  beginSend,
  charactersOver,
  dismissOutcome,
  endSend,
  resetDraft,
  ticketOf,
  updateDraft,
  useDraft,
  useSending,
  type Draft,
} from "./draft";

export type JobChoice = {
  id: string;
  label: string;
  /** The request's code (JF-000124), on the job the form was opened about. */
  code?: string;
};

// A deleted account (#592) is "Deleted user", here and on the pro's jobs below; a name the API
// withholds leaves "My job".
const customerChoice = (t: TFunction, { id, pro }: CustomerJob): JobChoice => {
  const name = pro.pro_deleted ? t("common.deletedUser") : pro.name;
  return { id, label: name ? t("support.job.withPro", { name }) : t("support.job.own") };
};

/**
 * The job of the customer's request the form was opened about (`contactAboutHref`, the job
 * screen's Contact support), with the request's code once it is read: null without a request, for
 * anyone but a signed-in customer, and until the job is answered. Both reads are the ones the job
 * screen holds already; the API answers only for the caller's own request.
 */
export function useJobAbout(requestId: string | undefined): JobChoice | null {
  const { t } = useTranslation();
  const generation = useSessionGeneration();
  const { status, user } = useSession();
  const enabled = requestId !== undefined && status === "signedIn" && user?.role === "customer";
  const { data: job } = useQuery({
    ...customerJobQueryOptions(requestId ?? "", generation),
    enabled,
  });
  const { data: request } = useQuery({ ...myRequestQueryOptions(requestId ?? ""), enabled });
  if (!enabled || !job) return null;
  return { ...customerChoice(t, job), code: request?.public_code };
}

/**
 * The jobs a message can be about: the customer's job under way, or the pro's current jobs, by
 * the name of the other person. Empty for someone with none, and the form then asks nothing. The
 * job the form was opened about comes first, with its request's code, even when the tabs' banner
 * follows another one.
 */
export function useJobChoices(about: JobChoice | null = null): JobChoice[] {
  const { t } = useTranslation();
  const { active } = useActiveJob();
  const { data: proJobs } = useProJobs({ refetchOnReturn: false });

  if (active || about) {
    const own = active ? [customerChoice(t, active.job)] : [];
    return about ? [about, ...own.filter(({ id }) => id !== about.id)] : own;
  }
  return (proJobs ?? []).map(({ id, customer_first_name, customer_deleted }) => {
    const name = customer_deleted ? t("common.deletedUser") : customer_first_name;
    return { id, label: name ? t("support.job.forCustomer", { name }) : t("support.job.own") };
  });
}

export type ContactForm = {
  draft: Draft;
  /** The chosen job, while it is still one of `jobs`. */
  jobId: string | null;
  /** The message as it would go, or null while it cannot (no topic, no text, too long). */
  ticket: Ticket | null;
  /** How many characters the text is past the limit. */
  over: number;
  /** A message is on its way: the server has not answered yet. */
  busy: boolean;
  /** The last message went: the form gives way to the confirmation. */
  sent: boolean;
  /** Why the last try did not go; the draft is still there. */
  failure: SendFailure | null;
  submit: () => void;
  writeAnother: () => void;
};

/**
 * The form's state and its one action (#274, part 2).
 *
 * - One message is on its way at a time. The lock is in the store beside the draft (`draft.ts`)
 *   and closes before anything else happens: a second tap in the same frame sends nothing, and
 *   neither does a form that was left mid-send and opened again, which comes back still waiting.
 * - A message that went clears the draft; one that did not stays, with the reason. A job the
 *   server refuses is taken off the draft. Nothing is sent again by itself.
 * - The send settles whether or not the form is still open. What became of it shows on the visit
 *   it settles in, or on the next one; once seen, it is not shown again.
 * - Everything is bound to the session the message was written in: an answer that lands after a
 *   sign-out touches neither the next person's draft nor their screen.
 */
export function useContactForm(jobs: readonly JobChoice[], aboutJobId?: string): ContactForm {
  const client = useQueryClient();
  const draft = useDraft();
  const { sendingIn, sent, failure } = useSending();
  const busy = sendingIn === useSessionGeneration();

  // Leaving the form ends the visit: its confirmation or failure notice does not greet the next.
  useEffect(() => dismissOutcome, []);

  // Opened about a job: that job is chosen once it is known. A choice made after it stands.
  useEffect(() => {
    if (aboutJobId !== undefined) updateDraft({ jobId: aboutJobId });
  }, [aboutJobId]);

  // A job that ended since it was chosen is no longer offered, so it is not sent either.
  const jobId = jobs.some((job) => job.id === draft.jobId) ? draft.jobId : null;
  const ticket = ticketOf({ ...draft, jobId });

  const submit = () => {
    if (!ticket) return;
    const generation = sessionGeneration();
    if (!beginSend(generation)) return;
    sendTicket(client, ticket, generation).then(
      () => {
        if (!isCurrentGeneration(generation)) return;
        resetDraft();
        endSend(generation, { sent: true });
      },
      (error: unknown) => {
        if (!isCurrentGeneration(generation)) return;
        const reason = sendFailureOf(error);
        if (reason === "invalidJob") updateDraft({ jobId: null });
        endSend(generation, { failure: reason });
      },
    );
  };

  return {
    draft,
    jobId,
    ticket,
    over: charactersOver(draft.message),
    busy,
    sent,
    failure,
    submit,
    writeAnother: dismissOutcome,
  };
}
