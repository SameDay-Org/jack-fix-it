import Link from "next/link";
import type { ReactNode } from "react";

import { DELETE_ACCOUNT_PATHS, PRIVACY_PATHS, TERMS_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";

import { LEGAL_HEADING, LEGAL_LINK, LEGAL_TITLE, LegalShell } from "./legal-shell";

/** The one contact the page gives, for deletion requests and questions (the owner's choice). */
export const SUPPORT_EMAIL = "support@johngotit.com";

/** The steps of the in-app deletion (D19), in order. */
export const DELETE_STEPS = ["open", "account", "choose", "password", "confirm"] as const;

/**
 * Each reason the API refuses a deletion for now (409, apps/api/app/modules/accounts/errors.py),
 * with its code. A tip still being paid is a payment in progress; a tip still owed to a Pro is a
 * payout on its way.
 */
export const REFUSALS = [
  ["paymentInProgress", "payment_in_progress"],
  ["activeJob", "active_job"],
  ["openDispute", "open_dispute"],
  ["refundPending", "refund_pending"],
  ["activeQuote", "active_quote"],
  ["payoutPending", "payout_pending"],
] as const;

/** What the deletion erases (accounts.service, accounts.eraser), one line each. */
const ERASED = [
  "login",
  "profile",
  "saved",
  "waitlist",
  "typed",
  "chat",
  "requests",
  "pro",
  "sessions",
] as const;

const LEGAL = { ns: "legal" } as const;
const LIST = "flex flex-col gap-2 pl-6";

/** A sentence with the support address in it: the address becomes a mailto link. */
function withEmail(text: string): ReactNode[] {
  return text.split(SUPPORT_EMAIL).flatMap((part, index) =>
    index === 0
      ? [part]
      : [
          <a key={index} href={`mailto:${SUPPORT_EMAIL}`} className={LEGAL_LINK}>
            {SUPPORT_EMAIL}
          </a>,
          part,
        ],
  );
}

/**
 * The public account deletion page (Google Play asks for one): how to delete an account in the
 * app, when the app refuses for now, how to ask by email without the app, what is erased, what
 * is kept and why. Its copy is the `legal` namespace's `deleteAccount`. Static, rendered on the
 * server, readable without JavaScript.
 */
export async function DeleteAccountPage({ locale }: { locale: Locale }) {
  const t = await getT(locale);
  const email = { ...LEGAL, email: SUPPORT_EMAIL };

  return (
    <LegalShell t={t} locale={locale} paths={DELETE_ACCOUNT_PATHS}>
      <h1 className={LEGAL_TITLE}>{t("deleteAccount.title", LEGAL)}</h1>
      <p>{t("deleteAccount.intro", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.steps.title", LEGAL)}</h2>
      <ol className={`${LIST} list-decimal`}>
        {DELETE_STEPS.map((step) => (
          <li key={step}>{t(`deleteAccount.steps.items.${step}`, LEGAL)}</li>
        ))}
      </ol>
      <p>{t("deleteAccount.steps.after", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.refused.title", LEGAL)}</h2>
      <p>{t("deleteAccount.refused.intro", LEGAL)}</p>
      <ul className={`${LIST} list-disc`}>
        {REFUSALS.map(([reason]) => (
          <li key={reason}>{t(`deleteAccount.refused.items.${reason}`, LEGAL)}</li>
        ))}
      </ul>
      <p>{t("deleteAccount.refused.after", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.noApp.title", LEGAL)}</h2>
      <p>{withEmail(t("deleteAccount.noApp.body", email))}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.erased.title", LEGAL)}</h2>
      <p>{t("deleteAccount.erased.intro", LEGAL)}</p>
      <ul className={`${LIST} list-disc`}>
        {ERASED.map((item) => (
          <li key={item}>{t(`deleteAccount.erased.items.${item}`, LEGAL)}</li>
        ))}
      </ul>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.kept.title", LEGAL)}</h2>
      <p>{t("deleteAccount.kept.body", LEGAL)}</p>
      <p>{t("deleteAccount.kept.shared", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.after.title", LEGAL)}</h2>
      <p>{t("deleteAccount.after.body", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.dataOnly.title", LEGAL)}</h2>
      <p>{t("deleteAccount.dataOnly.body", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.contact.title", LEGAL)}</h2>
      <p>{withEmail(t("deleteAccount.contact.body", email))}</p>
      <p>{t("deleteAccount.contact.entity", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.more.title", LEGAL)}</h2>
      <ul className={`${LIST} list-disc`}>
        <li>
          <Link href={PRIVACY_PATHS[locale]} prefetch={false} className={LEGAL_LINK}>
            {t("showcase.legal.privacy.title")}
          </Link>
        </li>
        <li>
          <Link href={TERMS_PATHS[locale]} prefetch={false} className={LEGAL_LINK}>
            {t("showcase.legal.terms.title")}
          </Link>
        </li>
      </ul>
    </LegalShell>
  );
}
