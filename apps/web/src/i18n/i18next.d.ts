import "i18next";

import type en from "./locales/en.json";
import type { legalEn } from "./locales/legal";

// Type-checks every t("...") key against the English catalogs.
declare module "i18next" {
  interface CustomTypeOptions {
    resources: { translation: typeof en; legal: typeof legalEn };
  }
}
