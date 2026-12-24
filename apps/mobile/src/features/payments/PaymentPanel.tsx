import { useQuery } from "@tanstack/react-query";
import { useFocusEffect } from "expo-router";
import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { ActivityIndicator, Text, View } from "react-native";

import { Button, Notice, Skeleton, StatusBadge } from "@/components/ui";
import { NotificationsPrompt } from "@/features/notifications/NotificationsPrompt";
import { formatMoney } from "@/features/quotes/format";
import type { PaymentLine } from "@/features/quotes/quoteText";
import { continuousCorners, tokens } from "@/theme";

import {
  takeAutoPay,
  useAutoPayPending,
  useConfirming,
  usePaymentSummary,
  type PaymentSummary,
} from "./paymentStore";
import { useCaptureProtection } from "./useCaptureProtection";
import { useJobConfirmation } from "./useJobConfirmation";
import { jobQueryOptions, type CustomerJob } from "./useRequestJob";
import { usePayQuote, type PayFailure } from "./usePayQuote";

export type PaymentPanelProps = {
  requestId: string;
  quoteId: string;
  /** The quote's price, shown on Pay until the API sends the total for the sheet. */
  amountCents: number;
  /** The pro's name as the card shows it, for Pay's spoken label. */
  pro: string;
  testID: string;
};

// Seen, not read: the card's summary label already says the quote was accepted.
const VISUAL_ONLY = {
  accessibilityElementsHidden: true,
  importantForAccessibility: "no-hide-descendants",
} as const;

/** The kit's large pill (min-h-14): the placeholder Pay leaves while the job is first looked up. */
const PAY_PLACEHOLDER_HEIGHT = 56;
/** About the note bubble's height (one callout line and its padding) while the job is looked up. */
const NOTE_PLACEHOLDER_HEIGHT = 48;

/**
 * Whether the card says "Paid" for a job in each status; a new status has to choose. A cancelled
 * or refunded job gets no payment word here: the notice says the job was cancelled, and what
 * became of the money is not the card's to claim (the refund rule is still open, #3).
 */
const SHOWS_PAID = {
  scheduled: true,
  on_the_way: true,
  in_progress: true,
  completed: true,
  confirmed: true,
  paid_out: true,
  disputed: true,
  refunded: false,
  cancelled: false,
} as const satisfies Record<CustomerJob["status"], boolean>;

/**
 * What the accepted quote's spoken summary says of its payment (#373), in step with this panel:
 * "Payment comes next" while it offers Pay, "paid" while it shows Paid, and nothing while it
 * looks the job up or confirms a payment (it says so itself), nor once the job was cancelled or
 * refunded. It reads what the panel's own look at the job found: an observer of that query that
 * never fetches, with the panel's options (the same session), so it cannot change what the
 * panel asks or when.
 */
export function usePaymentLine(requestId: string, quoteId: string): PaymentLine {
  const confirming = useConfirming(quoteId);
  const { data: job, isError } = useQuery({
    ...jobQueryOptions(requestId, confirming?.generation),
    enabled: false,
  });
  if (job) return SHOWS_PAID[job.status] ? "paid" : "none";
  if (confirming) return "none";
  return job === null || isError ? "next" : "none";
}

// Nothing for the customer to fix, so no alarm: the info tint. A failed payment is the danger one.
const CALM_FAILURES: ReadonlySet<PayFailure> = new Set([
  "notConfigured",
  "needsReview",
  "proNotHireable",
]);

/**
 * The accepted quote's payment, at the foot of its card: Pay while there is no job (a customer
 * who closed the sheet pays later from here), then "Confirming your payment…" while the job is
 * on its way, then a short "Paid": that the job is booked, where it stands and the way to it are
 * the request's notice above the quotes (#64), said once. A quote accepted a moment ago opens the
 * sheet as soon as the request screen is back in front (`requestAutoPay`). The total shows above
 * Pay once the API has priced the sheet; a failure says what happened in a notice, and Pay stays.
 * Saved cards that could not be loaded also get a Try again in the notice (#874): Pay's own flow
 * from the start, which reads them again. That notice says no charge was made only while the API
 * says nothing is booked (`noJob`) and this session never prepared the quote's payment (no
 * `summary`): the quote may be paid already, or an earlier sheet timed out with the charge made.
 */
export function PaymentPanel({ requestId, quoteId, amountCents, pro, testID }: PaymentPanelProps) {
  const { t } = useTranslation();
  const { phase, job, noJob } = useJobConfirmation(requestId, quoteId);
  const { busy, failure, pay } = usePayQuote(requestId, quoteId);
  const summary = usePaymentSummary(quoteId);
  const unpaid = phase === "unpaid" || phase === "loading";
  const autoPayPending = useAutoPayPending(quoteId);
  // Pay, the amount due and the sheet's launcher: out of screenshots, recordings and Recents while
  // the request screen is in front and a payment is due or confirming (#487). Once booked the
  // panel is a "Paid" badge, and the quote list around it stays capturable.
  useCaptureProtection("payment-panel", phase !== "booked");

  // Once the request screen is in front again, whichever comes last: the focus, or the hand-off.
  useFocusEffect(
    useCallback(() => {
      if (!unpaid || !autoPayPending) return;
      const auto = takeAutoPay(quoteId);
      if (auto) void pay(auto.generation);
    }, [autoPayPending, pay, quoteId, unpaid]),
  );

  if (phase === "booked" && job) {
    // No updates to promise on a cancelled or refunded job: no badge, and no pre-prompt either.
    if (!SHOWS_PAID[job.status]) return null;
    // Once booked, the job's updates are what notifications bring: the pre-prompt asks here, under
    // the badge (#334), on its own terms (the system can still ask, the card was not closed).
    return (
      <View className="gap-3">
        <View
          accessible
          accessibilityRole="text"
          accessibilityLabel={t("payment.paid")}
          // Around the pill only, so the reader's focus box is the badge and not the card's width.
          className="self-start"
          testID={`${testID}-paid`}
        >
          <StatusBadge label={t("payment.paid")} tone="success" />
        </View>
        <NotificationsPrompt audience="customer" testID={`${testID}-notifications`} />
      </View>
    );
  }
  if (phase === "confirming") {
    return (
      <Notice
        tone="info"
        title={t("payment.confirming.title")}
        body={t("payment.confirming.body")}
        testID={`${testID}-confirming`}
      >
        <ActivityIndicator
          {...VISUAL_ONLY}
          color={tokens.colors["navy-900"]}
          testID={`${testID}-confirming-spinner`}
        />
      </Notice>
    );
  }
  if (phase === "delayed") {
    return (
      <Notice
        tone="info"
        title={t("payment.delayed.title")}
        body={t("payment.delayed.body")}
        testID={`${testID}-delayed`}
      />
    );
  }

  // The first look at the job claims nothing: a paid quote must not read "Payment comes next".
  if (phase === "loading") {
    return (
      <View className="gap-3" testID={`${testID}-loading`}>
        <Skeleton width="100%" height={NOTE_PLACEHOLDER_HEIGHT} radius="md" />
        <Skeleton
          width="100%"
          height={PAY_PLACEHOLDER_HEIGHT}
          radius="pill"
          testID={`${testID}-pay-placeholder`}
        />
      </View>
    );
  }

  const price = formatMoney(summary?.customer_total_cents ?? amountCents);
  return (
    <View className="gap-3">
      <View {...VISUAL_ONLY} style={continuousCorners} className="rounded-md bg-green-500/10 p-3">
        <Text className="text-callout text-navy-900" testID={`${testID}-accepted-note`}>
          {t("quotes.acceptedNote")}
        </Text>
      </View>
      {summary ? <PaymentTotal summary={summary} testID={`${testID}-total`} /> : null}
      {failure ? (
        <Notice
          tone={CALM_FAILURES.has(failure) ? "info" : "danger"}
          title={t(`payment.failure.${failure}.title`)}
          body={
            failure === "walletUnknown" && (summary || !noJob)
              ? t("payment.failure.walletUnknown.bodyAfterPayment")
              : t(`payment.failure.${failure}.body`)
          }
          testID={`${testID}-failure`}
        >
          {failure === "walletUnknown" ? (
            <Button
              label={t("payment.failure.walletUnknown.retry")}
              variant="secondary"
              onPress={() => void pay()}
              testID={`${testID}-failure-retry`}
            />
          ) : null}
        </Notice>
      ) : null}
      <Button
        label={t("payment.pay", { price })}
        accessibilityLabel={t("payment.payLabel", { price, pro })}
        size="lg"
        loading={busy}
        onPress={() => void pay()}
        testID={`${testID}-pay`}
      />
    </View>
  );
}

/**
 * What the customer will pay, as the API priced it: the total, and the price and the tax under it
 * only when there is a tax (none in the MVP). One label for screen readers.
 */
function PaymentTotal({ summary, testID }: { summary: PaymentSummary; testID: string }) {
  const { t } = useTranslation();
  const total = formatMoney(summary.customer_total_cents);
  const taxed = summary.tax_cents > 0;
  const breakdown = taxed
    ? t("payment.breakdown", {
        price: formatMoney(summary.amount_cents),
        tax: formatMoney(summary.tax_cents),
      })
    : null;
  const label = t("payment.total", { total });

  return (
    <View
      accessible
      accessibilityLabel={breakdown ? `${label}, ${breakdown}` : label}
      className="gap-1"
      testID={testID}
    >
      <Text className="text-headline text-navy-900">{label}</Text>
      {breakdown ? (
        <Text className="text-footnote text-gray-500" testID={`${testID}-breakdown`}>
          {breakdown}
        </Text>
      ) : null}
    </View>
  );
}
