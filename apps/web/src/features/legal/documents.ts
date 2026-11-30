import { PRIVACY_PATHS, PRO_AGREEMENT_PATHS, TERMS_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";

import { type Block, parseMarkdown } from "./markdown";
import { PRIVACY_EN } from "./texts/privacy-en";
import { PRIVACY_ES } from "./texts/privacy-es";
import { PRO_AGREEMENT_EN } from "./texts/pro-agreement-en";
import { PRO_AGREEMENT_ES } from "./texts/pro-agreement-es";
import { TERMS_EN } from "./texts/terms-en";
import { TERMS_ES } from "./texts/terms-es";

/**
 * The legal documents the site publishes (#638): the ones the apps ask each account to accept
 * (#97; the API names their versions in TERMS_VERSION, PRIVACY_VERSION, PRO_AGREEMENT_VERSION).
 */
export const LEGAL_DOCUMENTS = ["terms", "privacy", "proAgreement"] as const;
export type LegalDocument = (typeof LEGAL_DOCUMENTS)[number];

/**
 * PLACEHOLDER: Cesar sets the effective dates below before merging (#638). Each is the day the
 * web PR goes live, as YYYY-MM-DD, the same day for all three. It is a legal fact the owner
 * sets: no agent picks it. Until it is a date, the pages show this text as it is.
 */
const EFFECTIVE_DATE_TO_BE_SET = "2026-11-30";

export const TERMS_VERSION = "terms-v2";
export const TERMS_EFFECTIVE_DATE: string = EFFECTIVE_DATE_TO_BE_SET;

export const PRIVACY_VERSION = "privacy-v2";
export const PRIVACY_EFFECTIVE_DATE: string = EFFECTIVE_DATE_TO_BE_SET;

export const PRO_AGREEMENT_VERSION = "pro-agreement-v2";
export const PRO_AGREEMENT_EFFECTIVE_DATE: string = EFFECTIVE_DATE_TO_BE_SET;

type Source = { version: string; effectiveDate: string; text: Record<Locale, string> };

const SOURCES: Record<LegalDocument, Source> = {
  terms: {
    version: TERMS_VERSION,
    effectiveDate: TERMS_EFFECTIVE_DATE,
    text: { en: TERMS_EN, es: TERMS_ES },
  },
  privacy: {
    version: PRIVACY_VERSION,
    effectiveDate: PRIVACY_EFFECTIVE_DATE,
    text: { en: PRIVACY_EN, es: PRIVACY_ES },
  },
  proAgreement: {
    version: PRO_AGREEMENT_VERSION,
    effectiveDate: PRO_AGREEMENT_EFFECTIVE_DATE,
    text: { en: PRO_AGREEMENT_EN, es: PRO_AGREEMENT_ES },
  },
};

/** Each document's page, in each language. */
export const LEGAL_PATHS: Record<LegalDocument, Record<Locale, string>> = {
  terms: TERMS_PATHS,
  privacy: PRIVACY_PATHS,
  proAgreement: PRO_AGREEMENT_PATHS,
};

/** A document as its page shows it: its own title, its version and date, then its sections. */
export type LegalText = {
  title: string;
  version: string;
  effectiveDate: string;
  blocks: Block[];
};

/**
 * The text opens with its title and two lines that name its version and say the date is the one
 * the app shows: the page states both itself, so those lines are left out. The version written
 * in the text must be the one declared above, or this throws.
 */
const HEAD = /^# ([^\n]+)\n\n\*\*[^*\n]+:\*\* (\S+)\n\*\*[^*\n]+:\*\* [^\n]+\n\n/;

export function legalText(document: LegalDocument, locale: Locale): LegalText {
  const source = SOURCES[document];
  const head = HEAD.exec(source.text[locale]);
  if (!head)
    throw new Error(`The ${locale} ${document} text does not open with its title and version`);
  const [whole, title, version] = head;
  if (version !== source.version) {
    throw new Error(`The ${locale} ${document} text is ${version}, not ${source.version}`);
  }
  return {
    title,
    version,
    effectiveDate: source.effectiveDate,
    blocks: parseMarkdown(source.text[locale].slice(whole.length)),
  };
}

/**
 * The effective date in the page's language ("December 1, 2026", "1 de diciembre de 2026"), or
 * the value as it is while it is not a date (the placeholder above).
 */
export function formatEffectiveDate(value: string, locale: Locale): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const date = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== value) return value;
  return new Intl.DateTimeFormat(locale === "es" ? "es-US" : "en-US", {
    dateStyle: "long",
    timeZone: "UTC",
  }).format(date);
}
