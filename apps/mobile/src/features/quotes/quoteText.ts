import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";

import { expiryAt } from "./expiry";
import {
  formatDateTime,
  formatLocale,
  formatMinutes,
  formatMoney,
  formatRating,
  joinFacts,
} from "./format";
import type { CustomerQuote } from "./useRequestQuotes";

/**
 * Where a quote stands for the customer: `accepted`; `expired` (by the server, or its
 * `expires_at` passed on screen); `open` to accept; `closed`, pending but not acceptable because
 * another quote of the request was accepted.
 */
export type QuoteState = "accepted" | "expired" | "open" | "closed";

/**
 * What an accepted quote's summary says of its payment (#373): that it comes next (Pay is what
 * the card offers), that it is paid (the job is booked), or nothing: while the job is first
 * looked up or the payment confirmed (the card says so itself), and once the job was cancelled or
 * refunded (where the money stands is not the card's to say).
 */
export type PaymentLine = "next" | "paid" | "none";

const ACCEPTED_KEYS = {
  next: "quotes.acceptedNote",
  paid: "quotes.acceptedPaid",
  none: "quotes.acceptedOnly",
} as const satisfies Record<PaymentLine, string>;

export function quoteStateOf(quote: CustomerQuote, now: number, anyAccepted: boolean): QuoteState {
  if (quote.status === "accepted") return "accepted";
  if (quote.status !== "pending" || expiryAt(quote.expires_at, now).kind === "expired") {
    return "expired";
  }
  return anyAccepted ? "closed" : "open";
}

export type QuoteText = {
  price: string;
  pro: string;
  duration: string;
  start: string;
  /** "★ 4.8 · 12 jobs · 8 years of experience"; "New" before the first review. */
  stats: string;
  /** "Expires in 3 h 20 min", "Expires Fri, Oct 31, 5:00 PM" or "Expired". */
  expiry: string;
  /**
   * The whole card in one sentence for screen readers: pro, verified, price, start, and the rest,
   * ending with the pro's approach when there is one.
   */
  summary: string;
};

/**
 * The pro's name, "Deleted user" for a deleted account (#592), or the neutral label when the API
 * withholds it; never an empty string.
 */
export const displayName = (
  t: TFunction,
  pro: Pick<CustomerQuote["pro"], "name" | "pro_deleted">,
): string =>
  pro.pro_deleted ? t("common.deletedUser") : pro.name?.trim() || t("quotes.proFallback");

export const proName = (t: TFunction, quote: CustomerQuote): string => displayName(t, quote.pro);

function expiryText(t: TFunction, quote: CustomerQuote, now: number, locale: string): string {
  const expiry = expiryAt(quote.expires_at, now);
  if (quote.status === "expired" || expiry.kind === "expired") return t("quotes.expired");
  if (expiry.kind === "date") {
    return t("quotes.expiresOn", { date: formatDateTime(quote.expires_at, locale) });
  }
  return t("quotes.expiresIn", { span: formatMinutes(t, expiry.minutes) });
}

export function quoteText(
  t: TFunction,
  quote: CustomerQuote,
  state: QuoteState,
  now: number,
  locale: string = formatLocale(),
  paymentLine: PaymentLine = "next",
): QuoteText {
  const { pro } = quote;
  const name = proName(t, quote);
  const price = formatMoney(quote.amount_cents, locale);
  const duration = t("quotes.duration", { span: formatMinutes(t, quote.duration_minutes) });
  const start = t("quotes.starts", { date: formatDateTime(quote.proposed_start_at, locale) });
  const rating = formatRating(pro.rating_avg, locale);
  const jobs = t("quotes.jobs", { count: pro.jobs_count });
  const years =
    pro.years_of_experience === null ? null : t("quotes.years", { count: pro.years_of_experience });
  const expiry = expiryText(t, quote, now, locale);

  const stats = joinFacts(
    [rating === null ? t("quotes.ratingNew") : `★ ${rating}`, jobs, years].filter(
      (part) => part !== null,
    ),
  );
  const summary = [
    name,
    pro.verified ? t("quotes.verified") : null,
    price,
    start,
    duration,
    rating === null ? t("quotes.notRated") : t("quotes.rated", { rating }),
    jobs,
    years,
    state === "accepted" ? t(ACCEPTED_KEYS[paymentLine]) : expiry,
    quote.approach ? t("quotes.approach.summary", { approach: quote.approach }) : null,
  ]
    .filter((part) => part !== null)
    .join(", ");

  return { price, pro: name, duration, start, stats, expiry, summary };
}

/** `quoteText` in the app's language, redrawn as `now` moves. */
export function useQuoteText(
  quote: CustomerQuote,
  state: QuoteState,
  now: number,
  paymentLine?: PaymentLine,
): QuoteText {
  const { t } = useTranslation();
  return quoteText(t, quote, state, now, formatLocale(), paymentLine);
}
