import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Text, View } from "react-native";

import { Button, Card, Skeleton, StatusBadge, TextSkeleton, VerifiedBadge } from "@/components/ui";
import { continuousCorners, tokens } from "@/theme";

import { useQuoteText, type PaymentLine, type QuoteState } from "./quoteText";
import { ApproachText, ScopeText } from "./QuoteNotes";
import type { CustomerQuote } from "./useRequestQuotes";

type QuoteCardProps = {
  quote: CustomerQuote;
  state: QuoteState;
  /** The time the labels are drawn at (see `useExpiryClock`). */
  now: number;
  onAccept: (quote: CustomerQuote) => void;
  onViewProfile: (quote: CustomerQuote) => void;
  /** What an accepted quote's footer shows instead of the plain note: its payment (#59). */
  payment?: ReactNode;
  /** What an accepted quote's summary says of that payment (#373); nothing by default. */
  paymentLine?: PaymentLine;
};

// Shown to sighted users only: the card's summary label already says it.
const VISUAL_ONLY = {
  accessibilityElementsHidden: true,
  importantForAccessibility: "no-hide-descendants",
} as const;

/**
 * One quote as a white bubble. The summary (price, duration, start, the pro) reads as one label;
 * the pro's "View profile", the scope and the Accept button stay separate controls. The price
 * leads because it is what customers compare first; one quote's Accept is a secondary pill,
 * since a list of them shares the screen and the confirmation carries the primary action, and
 * "View profile" is a ghost under the pro's name, in every state of the quote.
 */
export function QuoteCard({
  quote,
  state,
  now,
  onAccept,
  onViewProfile,
  payment,
  paymentLine,
}: QuoteCardProps) {
  const { t } = useTranslation();
  const text = useQuoteText(quote, state, now, paymentLine);
  const testID = `quote-${quote.id}`;

  return (
    <Card testID={testID} className="gap-4">
      <View
        accessible
        accessibilityLabel={text.summary}
        className="gap-3"
        testID={`${testID}-summary`}
      >
        {/* Full-width lines, not fit-content: Android can wrap a one-line text measured to fit
            by a sub-pixel ("Jack pro" broke in two at 160 dpi). The Accepted badge shares only
            the price's row, so the duration and the start keep the card's width; the price is
            one unbreakable word ("1.250,50 US$"), so the badge wraps below it when both do not
            fit, rather than the price breaking. */}
        <View className="gap-1">
          <View className="flex-row flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <Text className="text-title-1 text-navy-900">{text.price}</Text>
            {state === "accepted" ? (
              <StatusBadge
                label={t("quotes.accepted")}
                tone="success"
                testID={`${testID}-accepted`}
              />
            ) : null}
          </View>
          <Text className="text-callout text-gray-500">{text.duration}</Text>
          <Text className="text-callout text-gray-500">{text.start}</Text>
        </View>
        <View className="gap-1">
          <Text className="text-headline text-navy-900">
            {text.pro}
            {quote.pro.verified ? (
              <VerifiedBadge type="headline" testID={`${testID}-verified`} />
            ) : null}
          </Text>
          <Text className="text-footnote text-gray-500">{text.stats}</Text>
        </View>
      </View>
      {/* The ghost pill's padding pulls the label back to the text edge and into the card's
          rhythm, while the 48 dp target stays. */}
      <Button
        label={t("quotes.viewProfile")}
        accessibilityLabel={t("quotes.viewProfileLabel", { pro: text.pro })}
        variant="ghost"
        onPress={() => onViewProfile(quote)}
        className="-my-3 -ml-5 self-start"
        testID={`${testID}-profile`}
      />
      <ScopeText scope={quote.scope} testID={`${testID}-scope`} />
      {quote.approach ? (
        <ApproachText approach={quote.approach} testID={`${testID}-approach`} />
      ) : null}
      <QuoteFooter state={state} expiry={text.expiry} payment={payment} testID={testID}>
        <Button
          label={t("quotes.accept")}
          accessibilityLabel={t("quotes.acceptLabel", { pro: text.pro, price: text.price })}
          variant="secondary"
          onPress={() => onAccept(quote)}
          testID={`${testID}-accept`}
        />
      </QuoteFooter>
    </Card>
  );
}

type QuoteFooterProps = {
  state: QuoteState;
  expiry: string;
  /** The Accept button, shown only while the quote is open. */
  children: ReactNode;
  /** An accepted quote's payment, in place of the plain note. */
  payment?: ReactNode;
  testID: string;
};

/** What the customer can do with the quote now: accept it before it expires, or nothing more. */
function QuoteFooter({ state, expiry, children, payment, testID }: QuoteFooterProps) {
  const { t } = useTranslation();

  if (state === "accepted" && payment) return payment;
  if (state === "accepted") {
    return (
      <View {...VISUAL_ONLY} style={continuousCorners} className="rounded-md bg-green-500/10 p-3">
        <Text className="text-callout text-navy-900" testID={`${testID}-accepted-note`}>
          {t("quotes.acceptedNote")}
        </Text>
      </View>
    );
  }
  if (state === "expired") {
    return (
      <View {...VISUAL_ONLY}>
        <StatusBadge label={expiry} tone="neutral" testID={`${testID}-expired`} />
      </View>
    );
  }
  return (
    // The expiry wraps beside the button rather than pushing it to a line of its own.
    <View className="min-h-12 flex-row items-center justify-between gap-3">
      <Text
        {...VISUAL_ONLY}
        className="shrink text-footnote text-gray-500"
        testID={`${testID}-expiry`}
      >
        {expiry}
      </Text>
      {state === "open" ? children : null}
    </View>
  );
}

/** Pill-shaped like the Accept button: the kit's medium size (min-h-12) and about its width. */
const ACCEPT_PLACEHOLDER = { width: 96, height: 48 } as const;
/** About the width of "View profile" in the headline style, at the ghost's label height. */
const PROFILE_PLACEHOLDER = { width: 88, height: tokens.fontSize.headline.size } as const;

/**
 * A card-shaped placeholder with the loaded card's rows: every line is a `TextSkeleton` of the
 * same type style, so each row is exactly as tall as the text that replaces it, at any font
 * scale. The verified seal needs no row: it sits inside the name's line. The "View profile" ghost
 * has its own row (its own height, not a text line). A typical scope takes two lines here.
 */
export function QuoteCardSkeleton({ testID }: { testID?: string }) {
  return (
    <Card testID={testID} className="gap-4">
      <View className="gap-3">
        <View className="gap-1">
          <TextSkeleton type="title-1" width="35%" />
          <TextSkeleton type="callout" width="30%" />
          <TextSkeleton type="callout" width="75%" />
        </View>
        <View className="gap-1">
          <TextSkeleton type="headline" width="40%" />
          <TextSkeleton type="footnote" width="70%" />
        </View>
      </View>
      <View className="-my-3 min-h-12 justify-center" testID={testID && `${testID}-profile`}>
        <Skeleton {...PROFILE_PLACEHOLDER} />
      </View>
      <View style={continuousCorners} className="gap-1 rounded-md bg-gray-50 p-3">
        <TextSkeleton type="caption" width="35%" />
        {/* One block, no gap: the lines of one wrapped text sit flush. */}
        <View>
          <TextSkeleton type="callout" />
          <TextSkeleton type="callout" width="60%" />
        </View>
      </View>
      <View className="min-h-12 flex-row items-center justify-between gap-3">
        <View className="shrink grow">
          <TextSkeleton type="footnote" width="60%" />
        </View>
        <Skeleton {...ACCEPT_PLACEHOLDER} radius="pill" />
      </View>
    </Card>
  );
}
