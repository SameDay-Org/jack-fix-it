import type { ApiSchema } from "@jack/shared";
import type { ParseKeys } from "i18next";

import type { Language } from "@/i18n";

/** A legal document, by the API's own name for it (`GET /v1/me/terms` answers with these). */
export type LegalKind = ApiSchema<"TermsKind">;

type Role = ApiSchema<"UserRole">;

/**
 * The site that publishes the texts, its canonical domain. Every build opens the published pages,
 * dev builds included, so it is not an env var: the website is the only source of each text and of
 * its version.
 */
const LEGAL_SITE_ORIGIN = "https://johngotit.com";

/** Each document's page on the site (the web app's routes). */
const LEGAL_PATHS = {
  terms: "/terms",
  privacy: "/privacy",
  pro_agreement: "/pro-agreement",
} as const satisfies Record<LegalKind, string>;

/** Where the site puts a language's pages: English at the root, Spanish under `/es`. */
const LANGUAGE_PREFIXES = { en: "", es: "/es" } as const satisfies Record<Language, string>;

const CUSTOMER_KINDS: readonly LegalKind[] = ["terms", "privacy"];
const PRO_KINDS: readonly LegalKind[] = ["terms", "privacy", "pro_agreement"];

/** The catalog key of each document's name, the title of its page on the site. */
export const LEGAL_LABEL_KEYS = {
  terms: "legal.documents.terms",
  privacy: "legal.documents.privacy",
  pro_agreement: "legal.documents.proAgreement",
} as const satisfies Record<LegalKind, ParseKeys>;

/**
 * The documents a role accepts, in the order the screen lists them, as the API's `KINDS_BY_ROLE`:
 * a pro also accepts the Pro Agreement. Staff accept none on the API, and see the customer's two.
 */
export function legalKindsFor(role: Role | undefined): readonly LegalKind[] {
  return role === "pro" ? PRO_KINDS : CUSTOMER_KINDS;
}

/** A document's published page in a language. It carries nothing about the account. */
export function legalPageUrl(kind: LegalKind, language: Language): string {
  return `${LEGAL_SITE_ORIGIN}${LANGUAGE_PREFIXES[language]}${LEGAL_PATHS[kind]}`;
}
