import type { Metadata } from "next";

import { localizedMetadata } from "@/features/site/metadata";
import { DELETE_ACCOUNT_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";

import { LEGAL_PATHS, type LegalDocument } from "./documents";

/**
 * A legal page's metadata (#638): its title and description, and, with SITE_URL set, its
 * canonical address and its twin in the other language (features/site/metadata.ts). Indexable:
 * the pages hold the published texts.
 */
export async function legalMetadata(locale: Locale, document: LegalDocument): Promise<Metadata> {
  const t = await getT(locale);
  return localizedMetadata({
    locale,
    paths: LEGAL_PATHS[document],
    title: `${t(`showcase.legal.${document}.title`)} · ${t("brand.name")}`,
    description: t(`showcase.legal.${document}.description`),
    siteName: t("brand.name"),
  });
}

/**
 * The account deletion page's metadata: its title (which names the brand already) and
 * description, and, with SITE_URL set, its canonical address and twin. Indexable: Google Play
 * links to it.
 */
export async function deleteAccountMetadata(locale: Locale): Promise<Metadata> {
  const t = await getT(locale);
  return localizedMetadata({
    locale,
    paths: DELETE_ACCOUNT_PATHS,
    title: t("deleteAccount.title", { ns: "legal" }),
    description: t("deleteAccount.description", { ns: "legal" }),
    siteName: t("brand.name"),
  });
}
