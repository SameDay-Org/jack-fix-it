import type { Metadata } from "next";

import { localizedMetadata } from "@/features/site/metadata";
import { SUPPORT_PATHS } from "@/features/site/routes";
import type { Locale } from "@/i18n/config";
import { getT } from "@/i18n/server";

/**
 * The support page's metadata (#644): its title and description, and, with SITE_URL set, its
 * canonical address and its twin in the other language. Not indexed until the footer links the
 * page (#714), like the request flow.
 */
export async function supportMetadata(locale: Locale): Promise<Metadata> {
  const t = await getT(locale);
  return {
    ...localizedMetadata({
      locale,
      paths: SUPPORT_PATHS,
      title: `${t("support.title")} · ${t("brand.name")}`,
      description: t("support.description"),
      siteName: t("brand.name"),
    }),
    robots: { index: false, follow: false },
  };
}
