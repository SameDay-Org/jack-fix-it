import type { TFunction } from "i18next";
import { notFound } from "next/navigation";
import type { ReactNode } from "react";

import { SUPPORT_EMAIL } from "@/features/legal/delete-account-page";
import { LEGAL_HEADING, LEGAL_LINK, LEGAL_TITLE, LegalShell } from "@/features/legal/legal-shell";
import { SUPPORT_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";

import { sendSupportMessage } from "./actions";
import { supportFormEnabled } from "./config";
import { MESSAGE_MAX_LENGTH, NAME_MAX_LENGTH, SUPPORT_TOPICS } from "./fields";
import { SupportForm } from "./support-form";
import type { SupportFormText, SupportTopic } from "./types";

/** What the page tells people to check first, in order. */
export const BEFORE_YOU_WRITE = ["deleteAccount", "talkToJohn"] as const;

/** The support address as a plain link (no subject: any topic). */
const SUPPORT_MAILTO = `mailto:${SUPPORT_EMAIL}`;

/** A sentence with the support address in it: the address becomes the link. */
function withEmail(text: string): ReactNode[] {
  return text.split(SUPPORT_EMAIL).flatMap((part, index) =>
    index === 0
      ? [part]
      : [
          <a key={index} href={SUPPORT_MAILTO} className={LEGAL_LINK}>
            {SUPPORT_EMAIL}
          </a>,
          part,
        ],
  );
}

function formText(t: TFunction): SupportFormText {
  const topics = Object.fromEntries(
    SUPPORT_TOPICS.map((topic) => [topic, t(`support.form.topics.${topic}`)]),
  ) as Record<SupportTopic, string>;
  return {
    title: t("support.form.title"),
    name: t("support.form.name"),
    email: t("support.form.email"),
    topic: t("support.form.topic"),
    topicPlaceholder: t("support.form.topicPlaceholder"),
    topics,
    message: t("support.form.message"),
    messageHint: t("support.form.messageHint", { max: MESSAGE_MAX_LENGTH }),
    submit: t("support.form.submit"),
    noScript: t("support.form.noScript", { email: SUPPORT_EMAIL }),
    sending: t("support.form.sending"),
    sent: t("support.form.sent"),
    honeypot: t("support.form.honeypot"),
    fieldErrors: {
      name: t("support.form.fieldErrors.name", { max: NAME_MAX_LENGTH }),
      email: t("support.form.fieldErrors.email"),
      topic: t("support.form.fieldErrors.topic"),
      message: t("support.form.fieldErrors.message", { max: MESSAGE_MAX_LENGTH }),
    },
    errors: {
      invalid: t("support.form.errors.invalid"),
      rate_limited: t("support.form.errors.rate_limited", { email: SUPPORT_EMAIL }),
      unavailable: t("support.form.errors.unavailable"),
    },
  };
}

/**
 * The public support page (#644; Apple asks for a Support URL): what the team does with a
 * message, the support address, what to check first, then the form, which sends a ticket to the
 * team (`POST /v1/support/public-tickets`, through this server's action). Rendered on the
 * server; only the form runs in the browser. Not linked from the footer or the sitemap, and not
 * indexed (metadata.ts), until the API's limits fail closed (#714). Off (a 404) unless
 * SUPPORT_FORM_ENABLED (config.ts).
 */
export async function SupportPage({ locale }: { locale: Locale }) {
  if (!supportFormEnabled()) notFound();
  const t = await getT(locale);

  return (
    <LegalShell t={t} locale={locale} paths={SUPPORT_PATHS}>
      <h1 className={LEGAL_TITLE}>{t("support.title")}</h1>
      <p>{t("support.intro")}</p>
      <p>{withEmail(t("support.emailLine", { email: SUPPORT_EMAIL }))}</p>

      <h2 className={LEGAL_HEADING}>{t("support.before.title")}</h2>
      <ul className="flex list-disc flex-col gap-2 pl-6">
        {BEFORE_YOU_WRITE.map((item) => (
          <li key={item}>{t(`support.before.${item}`)}</li>
        ))}
      </ul>

      <SupportForm locale={locale} text={formText(t)} send={sendSupportMessage} />
    </LegalShell>
  );
}
