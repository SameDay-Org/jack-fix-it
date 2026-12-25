import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useFocusEffect } from "expo-router";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AccessibilityInfo } from "react-native";

import {
  apiPost,
  ApiError,
  isCurrentGeneration,
  NetworkError,
  SessionExpiredError,
  sessionGeneration,
} from "@/api";
import { showToast } from "@/components/ui";
import { invalidateMyRequests } from "@/features/history/useMyRequests";
import { refreshCustomerJob } from "@/features/jobs/api";
// The module alone: the wallet's barrel brings its screens with it.
import { checkWallet, useAddFirstCard, type AddFailure } from "@/features/payment-methods/api";
import { formatMoney } from "@/features/quotes/format";
import { quotesQueryKey } from "@/features/quotes/useRequestQuotes";

import { openPaymentSheet, type SheetResult } from "./paymentSheet";
import { rememberSummary, startConfirming, type PaymentSheetOut } from "./paymentStore";
import { claimSheet } from "./sheetLock";
import { jobQueryKey } from "./useRequestJob";

/**
 * Why a payment did not start or could not be confirmed, for the card to say calmly; Pay stays.
 * From the API: `offline` (no answer), `notConfigured` (503 not_configured), `needsReview` (409
 * payment_needs_review: support resolves it), `proNotHireable` (409 pro_not_hireable), `generic`
 * (any other failure: 502, 503, 5xx). From the sheet: `sheetFailed`, `sheetTimeout`,
 * `sheetUnavailable` (it could not open). From the first card's step (#565), before this attempt
 * asks for a payment (an earlier one may have paid): `walletUnknown` (the saved cards could not be listed, so whether the step is owed
 * is not known; `pay` again lists them again), `cardUnavailable` (the card form could not open),
 * `cardFailed` (Stripe could not save the card), `cardTimeout`.
 */
export type PayFailure =
  | "offline"
  | "notConfigured"
  | "needsReview"
  | "proNotHireable"
  | "generic"
  | "sheetFailed"
  | "sheetTimeout"
  | "sheetUnavailable"
  | "walletUnknown"
  | "cardUnavailable"
  | "cardFailed"
  | "cardTimeout";

export type PayState = { busy: boolean; failure: PayFailure | null };

const IDLE: PayState = { busy: false, failure: null };

const SHEET_FAILURES: Record<Extract<SheetResult, { kind: "failed" }>["reason"], PayFailure> = {
  failed: "sheetFailed",
  timeout: "sheetTimeout",
  unavailable: "sheetUnavailable",
};

/** What the API answered when asked for the payment's sheet: the sheet, or what it threw. */
type Prepared = { sheet: PaymentSheetOut } | { error: unknown };

/** Why the first card was not saved, in the payment's words: the wallet's reasons, fewer. */
const CARD_FAILURES: Record<AddFailure, PayFailure> = {
  offline: "offline",
  unavailable: "cardUnavailable",
  rateLimited: "cardUnavailable",
  generic: "cardUnavailable",
  sheetUnavailable: "cardUnavailable",
  sheetFailed: "cardFailed",
  sheetTimeout: "cardTimeout",
};

function refreshQuotes(queryClient: QueryClient, requestId: string): void {
  void queryClient.invalidateQueries({ queryKey: quotesQueryKey(requestId) });
  void queryClient.invalidateQueries({ queryKey: jobQueryKey(requestId) });
  // The quote may have been paid elsewhere: the request's notice (#64) looks for the job as well.
  refreshCustomerJob(queryClient, requestId, sessionGeneration());
  void invalidateMyRequests(queryClient);
}

/**
 * Pays for the accepted quote: asks the API for the sheet (`POST …/payment`, safe to repeat: the
 * same PaymentIntent with a new CustomerSession), opens Stripe's Payment Sheet, and records a
 * payment the sheet reports as done so the card can confirm it (`startConfirming`). Every step
 * belongs to the session the tap started in: after a sign-out or another sign-in nothing more is
 * sent or opened, and a late answer changes nothing. The sheet only opens while the card is still
 * mounted and the request screen is in front (#801): an answer that lands with another screen in
 * front ends the attempt, and Pay is offered again on the way back. The total is announced as the
 * sheet opens (#487): never after the screen left, nor for a sheet that does not open. A 409 that
 * means the quote changed (`payment_not_available`, or a 404: the quote is gone) refreshes the
 * quotes and says so in a toast; canceling the sheet says nothing.
 *
 * A customer with no saved card adds one first (#565). The API saves no card from the payment's
 * own sheet (`payment_method_save: "disabled"`, #253c), so a card typed there would be asked for
 * again by the tip. Whether a card is saved is known before the API is asked for the sheet
 * (`checkWallet`: a wallet already listed with a card asks nothing; any other is listed first),
 * since that call creates the payment and its PaymentIntent. With a card, the payment is the one
 * above, unchanged. With none, the wallet's Add a card runs first (`useAddFirstCard`: its
 * SetupIntent, its sheet, its default rule); the API is asked for the sheet only once Stripe has
 * the card, and once the wallet has applied its rule the payment's sheet opens and lists the
 * card. Closing the card's sheet ends the attempt with no payment created, nothing charged and
 * nothing said; a card that could not be saved says why, and Pay stays. A wallet that could not
 * be listed opens no sheet and asks for no payment: the payment's sheet without the step would
 * take a card it cannot keep.
 */
export function usePayQuote(requestId: string, quoteId: string) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const addFirstCard = useAddFirstCard();
  const [state, setState] = useState<PayState>(IDLE);
  const mounted = useRef(true);
  // Ends a payment still waiting for Stripe's reset when the card goes away (`openPaymentSheet`).
  const leaving = useRef<AbortController | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      leaving.current?.abort();
    };
  }, []);

  // Whether the request screen is in front: the total is said only over the protected screen
  // (#487), since TalkBack may display what it speaks.
  const focused = useRef(false);
  useFocusEffect(
    useCallback(() => {
      focused.current = true;
      return () => {
        focused.current = false;
      };
    }, []),
  );

  const show = useCallback((next: PayState) => {
    if (mounted.current) setState(next);
  }, []);

  const failFromApi = useCallback(
    (error: unknown) => {
      if (error instanceof SessionExpiredError) return show(IDLE); // the session's screens take over
      if (error instanceof NetworkError) return show({ busy: false, failure: "offline" });
      if (!(error instanceof ApiError)) return show({ busy: false, failure: "generic" });
      if (
        error.status === 404 ||
        (error.status === 409 && error.code === "payment_not_available")
      ) {
        refreshQuotes(queryClient, requestId);
        showToast({ message: t("payment.notAvailable"), tone: "danger" });
        return show(IDLE);
      }
      if (error.status === 409 && error.code === "pro_not_hireable") {
        refreshQuotes(queryClient, requestId);
        return show({ busy: false, failure: "proNotHireable" });
      }
      if (error.status === 409 && error.code === "payment_needs_review") {
        return show({ busy: false, failure: "needsReview" });
      }
      if (error.status === 503 && error.code === "not_configured") {
        return show({ busy: false, failure: "notConfigured" });
      }
      return show({ busy: false, failure: "generic" });
    },
    [queryClient, requestId, show, t],
  );

  /** Starts a payment; `generation` pins it to the session an earlier step started in (accept). */
  const pay = useCallback(
    async (generation: number = sessionGeneration()) => {
      if (!isCurrentGeneration(generation)) return;
      // One sheet at a time, whichever card or flow asks: a second ask is ignored.
      const release = claimSheet();
      if (!release) return;
      show({ busy: true, failure: null });
      const current = () => isCurrentGeneration(generation);
      const controller = new AbortController();
      leaving.current = controller;
      // Not over another screen (#801): an answer that lands with the request screen behind
      // another ends the attempt (Pay is offered again on the way back).
      const stillWanted = () => mounted.current && focused.current && current();
      // Said only over the protected screen (#487).
      const announce = (message: string) => {
        if (focused.current) AccessibilityInfo.announceForAccessibility(message);
      };
      /** Asks the API for the sheet as it prepares it now. Never rejects: `take` reads the answer. */
      const prepare = (): Promise<Prepared> =>
        apiPost("/v1/requests/{request_id}/quotes/{quote_id}/payment", undefined, {
          auth: true,
          generation,
          params: { request_id: requestId, quote_id: quoteId },
        }).then(
          (sheet) => ({ sheet }),
          (error: unknown) => ({ error }),
        );
      /** An answer's sheet; undefined once the API refused (said here) or the session ended. */
      const take = (answer: Prepared) => {
        if (!current()) return undefined;
        if ("error" in answer) {
          failFromApi(answer.error);
          return undefined;
        }
        rememberSummary(quoteId, answer.sheet);
        return answer.sheet;
      };
      try {
        // Known before anything is asked of the payment: asking for it creates it (#565).
        const wallet = await checkWallet(queryClient, generation);
        // The session ended meanwhile, as the wallet's read says it: its screens take over.
        if (wallet === "ended") return show(IDLE);
        if (wallet === "offline") return show({ busy: false, failure: "offline" });
        if (wallet === "failed") return show({ busy: false, failure: "walletUnknown" });
        let asked: Promise<Prepared>;
        if (wallet === "empty") {
          // No card form is asked for once the card went away or another screen is in front (#801).
          if (!stillWanted()) return show(IDLE);
          // The payment is asked for only once Stripe has the card: a card form that is closed, or
          // a card that is not saved, leaves no payment behind. Asked while the wallet applies its
          // rule to the card, so the customer waits for the slower of the two, not for both. Not
          // for a screen that left meanwhile (#801).
          const next: { asked?: Promise<Prepared> } = {};
          const added = await addFirstCard({
            generation,
            stillWanted,
            signal: controller.signal,
            onPresent: () => announce(t("payment.cardFirstAnnouncement")),
            onSaved: () => {
              if (stillWanted()) next.asked = prepare();
            },
          });
          if (added.kind === "failed") {
            return show({ busy: false, failure: CARD_FAILURES[added.failure] });
          }
          // Not saved (closed, or the card went away), or saved for a screen no longer in front.
          if (!next.asked) return show(IDLE);
          asked = next.asked;
        } else {
          asked = prepare(); // a saved card: the payment, as it was before the first card's step
        }
        // Read once the wallet is done: what the API says of the payment comes after "Card saved".
        const sheet = take(await asked);
        if (!sheet) return;

        const total = formatMoney(sheet.customer_total_cents);
        const result = await openPaymentSheet(sheet, {
          merchantName: t("brand.name"),
          stillWanted,
          signal: controller.signal,
          onPresent: () => announce(t("payment.summaryAnnouncement", { total })),
        });
        // Paid for another account's session: nothing of it is shown to this one.
        if (!current()) return;
        if (result.kind === "paid") {
          startConfirming(quoteId, { since: Date.now(), generation }); // the card asks for the job
          show(IDLE);
        } else if (result.kind === "failed") {
          show({ busy: false, failure: SHEET_FAILURES[result.reason] });
        } else {
          show(IDLE); // canceled, or the card went away before the sheet opened
        }
      } finally {
        if (leaving.current === controller) leaving.current = null;
        release();
        if (!current()) show(IDLE);
      }
    },
    [addFirstCard, failFromApi, queryClient, quoteId, requestId, show, t],
  );

  return { ...state, pay };
}
