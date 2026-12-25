import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { ScrollView, Text, View } from "react-native";

import { Button, Card, Notice } from "@/components/ui";
import { BackButton } from "@/features/auth/components/BackButton";
import {
  formatDateTime,
  formatMinutes,
  formatMoneyExact,
  formatRate,
} from "@/features/quotes/format";

import { split } from "./money";
import type { QuoteCreate } from "./quoteDraft";

/** A tap on Send this soon after the fee changed was meant for the old one, such as a double tap. */
export const FEE_READ_MS = 1000;

type QuoteReviewStepProps = {
  /** What Send sends, its fee included: the amounts here are of this fee and no other. */
  body: QuoteCreate;
  /** Which change of the fee is news (#884), null for none: Send says yes to the new one. */
  feeChange: number | null;
  sending: boolean;
  /** An earlier send got no clear answer: the quote may be stored, and it can go again. */
  unconfirmed: boolean;
  onSend: () => void;
  onEdit: () => void;
};

/**
 * The quote as it will go out, with one sentence on top ("Send quote for $100.00 · you'll
 * receive $85.00"), then Send and Edit under the scrolling quote, always in view. Sending disables
 * both; a send with no clear answer keeps everything and says so, and Send becomes Try again. A fee
 * that changed says so above Send, with what the pro will receive now, and waits for them to send.
 */
export function QuoteReviewStep({
  body,
  feeChange,
  sending,
  unconfirmed,
  onSend,
  onEdit,
}: QuoteReviewStepProps) {
  const { t } = useTranslation();
  // The one preview of what the pro receives: the summary and the notice both show it.
  const payout = formatMoneyExact(split(body.amount_cents, body.fee_rate_bps).proPayoutCents);

  const feeJustChanged = useRef(false);
  useEffect(() => {
    if (feeChange === null) return undefined;
    feeJustChanged.current = true;
    const settle = () => {
      feeJustChanged.current = false;
    };
    const timer = setTimeout(settle, FEE_READ_MS);
    return () => {
      clearTimeout(timer);
      settle();
    };
  }, [feeChange]);
  const send = () => {
    if (!feeJustChanged.current) onSend();
  };

  return (
    <>
      <ScrollView contentContainerClassName="gap-6 px-4 pb-6 pt-2" testID="quote-review-step">
        <BackButton beforeBack={() => (sending ? undefined : onEdit())} />
        <View className="gap-2">
          <Text accessibilityRole="header" className="text-title-1 text-navy-900">
            {t("quoteForm.review.title")}
          </Text>
          <Text className="text-callout text-gray-500">{t("quoteForm.review.subtitle")}</Text>
        </View>

        <View className="rounded-lg bg-navy-900 p-5" testID="quote-review-summary">
          <Text className="text-title-2 text-white">
            {t("quoteForm.review.summary", {
              price: formatMoneyExact(body.amount_cents),
              payout,
            })}
          </Text>
        </View>

        <Card className="gap-4">
          <Row label={t("quoteForm.scope.label")} value={body.scope} testID="quote-review-scope" />
          {body.approach ? (
            <Row
              label={t("quoteForm.approach.label")}
              value={body.approach}
              testID="quote-review-approach"
            />
          ) : null}
          <Row
            label={t("quoteForm.review.duration")}
            value={formatMinutes(t, body.duration_minutes)}
            testID="quote-review-duration"
          />
          <Row
            label={t("quoteForm.review.start")}
            value={formatDateTime(body.proposed_start_at)}
            testID="quote-review-start"
          />
        </Card>
      </ScrollView>

      <View className="gap-3 px-4 pb-4 pt-3">
        {feeChange !== null ? (
          <Notice
            tone="info"
            title={t("quoteForm.review.feeChanged.title", { rate: formatRate(body.fee_rate_bps) })}
            // With a send unconfirmed the quote may be stored, and at the fee it went with.
            body={
              unconfirmed
                ? t("quoteForm.review.unconfirmed")
                : t("quoteForm.review.feeChanged.body", { payout })
            }
            testID="quote-fee-changed"
          />
        ) : unconfirmed && !sending ? (
          <Text
            accessibilityRole="alert"
            accessibilityLiveRegion="polite"
            className="text-callout text-danger"
            testID="quote-send-failed"
          >
            {t("quoteForm.review.unconfirmed")}
          </Text>
        ) : null}
        <Button
          label={
            unconfirmed && feeChange === null
              ? t("quoteForm.review.retry")
              : t("quoteForm.review.send")
          }
          size="lg"
          onPress={send}
          loading={sending}
          testID="quote-send"
        />
        <Button
          label={t("quoteForm.review.edit")}
          variant="secondary"
          size="lg"
          onPress={onEdit}
          disabled={sending}
          testID="quote-edit"
        />
      </View>
    </>
  );
}

type RowProps = { label: string; value: string; testID: string };

/** One part of the quote, read as "What's included, Paint the hallway…". */
function Row({ label, value, testID }: RowProps) {
  return (
    <View accessible className="gap-0.5" testID={testID}>
      <Text className="text-footnote text-gray-500">{label}</Text>
      <Text className="text-body text-navy-900">{value}</Text>
    </View>
  );
}
