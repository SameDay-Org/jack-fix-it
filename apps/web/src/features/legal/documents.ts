import type { TFunction } from "i18next";

import { PRIVACY_PATHS, PRO_AGREEMENT_PATHS, TERMS_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";

import { type Block, parseMarkdown } from "./markdown";

/**
 * The legal documents the site publishes (#638): the ones the apps ask each account to accept
 * (#97; the API names their versions in TERMS_VERSION, PRIVACY_VERSION, PRO_AGREEMENT_VERSION).
 */
export const LEGAL_DOCUMENTS = ["terms", "privacy", "proAgreement"] as const;
export type LegalDocument = (typeof LEGAL_DOCUMENTS)[number];

/**
 * The day the three documents take effect, as YYYY-MM-DD: the day the pages go live, set by the
 * owner (Cesar). It is a legal fact the owner sets: no agent picks it.
 * v2: 2026-11-30 (#638). v3: set by Cesar 2026-12-26 (#967).
 */
const OWNER_SET_EFFECTIVE_DATE = "2026-12-26";

export const TERMS_VERSION = "terms-v3";
export const TERMS_EFFECTIVE_DATE: string = OWNER_SET_EFFECTIVE_DATE;

export const PRIVACY_VERSION = "privacy-v3";
export const PRIVACY_EFFECTIVE_DATE: string = OWNER_SET_EFFECTIVE_DATE;

export const PRO_AGREEMENT_VERSION = "pro-agreement-v3";
export const PRO_AGREEMENT_EFFECTIVE_DATE: string = OWNER_SET_EFFECTIVE_DATE;

type Source = { version: string; effectiveDate: string };

const SOURCES: Record<LegalDocument, Source> = {
  terms: { version: TERMS_VERSION, effectiveDate: TERMS_EFFECTIVE_DATE },
  privacy: { version: PRIVACY_VERSION, effectiveDate: PRIVACY_EFFECTIVE_DATE },
  proAgreement: { version: PRO_AGREEMENT_VERSION, effectiveDate: PRO_AGREEMENT_EFFECTIVE_DATE },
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

/**
 * A document in the translator's language. Its text is the document's entry in the `legal`
 * i18next namespace (`src/i18n/locales/legal`).
 */
export function legalText(t: TFunction, document: LegalDocument): LegalText {
  const source = SOURCES[document];
  const markdown = t(document, { ns: "legal" });
  const head = HEAD.exec(markdown);
  if (!head) throw new Error(`The ${document} text does not open with its title and version`);
  const [whole, title, version] = head;
  if (version !== source.version) {
    throw new Error(`The ${document} text is ${version}, not ${source.version}`);
  }
  return {
    title,
    version,
    effectiveDate: source.effectiveDate,
    blocks: parseMarkdown(markdown.slice(whole.length)),
  };
}

/**
 * The effective date in the page's language ("December 26, 2026", "26 de diciembre de 2026"),
 * or the value as it is if it is not a valid date.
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
