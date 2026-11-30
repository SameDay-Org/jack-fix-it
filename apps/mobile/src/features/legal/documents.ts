import type { Language } from "@/i18n";

import { LEGAL_TEXTS_EN } from "./texts/en";
import { LEGAL_TEXTS_ES } from "./texts/es";

/** The three documents a person accepts, in the order the legal screen lists them. */
export type LegalDocumentId = "terms" | "privacy" | "proAgreement";

export const LEGAL_DOCUMENT_IDS: readonly LegalDocumentId[] = ["terms", "privacy", "proAgreement"];

const TEXTS: Record<Language, Record<LegalDocumentId, string>> = {
  en: LEGAL_TEXTS_EN,
  es: LEGAL_TEXTS_ES,
};

/** The page of each document on the website, before the language prefix. */
const PATHS: Record<LegalDocumentId, string> = {
  terms: "terms",
  privacy: "privacy",
  proAgreement: "pro-agreement",
};

/** The version-locked Markdown of a document in a language (`texts/`). */
export function legalText(id: LegalDocumentId, language: Language): string {
  return TEXTS[language][id];
}

/** Public site origin, inlined at build time. Default: the production site. */
const SITE_ORIGIN = process.env.EXPO_PUBLIC_SITE_URL ?? "https://johngotit.com";

/**
 * The public page of a document in a language: `/terms`, `/privacy`, `/pro-agreement`, and the
 * Spanish pages under `/es`. Those pages carry the same texts as the app (the English controls).
 */
export function publicLegalUrl(
  id: LegalDocumentId,
  language: Language,
  origin: string = SITE_ORIGIN,
): string {
  const prefix = language === "es" ? "/es" : "";
  return `${origin.replace(/\/+$/, "")}${prefix}/${PATHS[id]}`;
}
