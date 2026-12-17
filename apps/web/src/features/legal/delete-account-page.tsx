import type { ReactNode } from "react";

import { DELETE_ACCOUNT_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";

import { LEGAL_HEADING, LEGAL_LINK, LEGAL_TITLE, LegalShell } from "./legal-shell";

/** The one contact the page gives, for deletion requests (the owner's choice). */
export const SUPPORT_EMAIL = "support@johngotit.com";
/** The subject support looks for, in either language; the mailto link fills it in. */
export const DELETION_SUBJECT = "Account deletion";
export const DELETION_MAILTO = `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(DELETION_SUBJECT)}`;

/** The steps of the in-app deletion (D19), in order. */
export const DELETE_STEPS = ["open", "account", "choose", "password", "confirm"] as const;

const LEGAL = { ns: "legal" } as const;

/** A sentence with the support address in it: the address becomes the mailto link. */
function withEmail(text: string): ReactNode[] {
  return text.split(SUPPORT_EMAIL).flatMap((part, index) =>
    index === 0
      ? [part]
      : [
          <a key={index} href={DELETION_MAILTO} className={LEGAL_LINK}>
            {SUPPORT_EMAIL}
          </a>,
          part,
        ],
  );
}

/**
 * The public account deletion page (Google Play asks for one): the steps to delete an account
 * in the app, then, at the end, how to ask by email. Its copy is the `legal` namespace's
 * `deleteAccount`. Static, rendered on the server, readable without JavaScript.
 */
export async function DeleteAccountPage({ locale }: { locale: Locale }) {
  const t = await getT(locale);

  return (
    <LegalShell t={t} locale={locale} paths={DELETE_ACCOUNT_PATHS}>
      <h1 className={LEGAL_TITLE}>{t("deleteAccount.title", LEGAL)}</h1>
      <p>{t("deleteAccount.intro", LEGAL)}</p>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.steps.title", LEGAL)}</h2>
      <ol className="flex list-decimal flex-col gap-2 pl-6">
        {DELETE_STEPS.map((step) => (
          <li key={step}>{t(`deleteAccount.steps.items.${step}`, LEGAL)}</li>
        ))}
      </ol>

      <h2 className={LEGAL_HEADING}>{t("deleteAccount.email.title", LEGAL)}</h2>
      <p>
        {withEmail(
          t("deleteAccount.email.body", {
            ...LEGAL,
            email: SUPPORT_EMAIL,
            subject: DELETION_SUBJECT,
          }),
        )}
      </p>
    </LegalShell>
  );
}
