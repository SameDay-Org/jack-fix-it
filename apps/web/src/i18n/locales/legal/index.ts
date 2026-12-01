import { PRIVACY_EN } from "./privacy-en";
import { PRIVACY_ES } from "./privacy-es";
import { PRO_AGREEMENT_EN } from "./pro-agreement-en";
import { PRO_AGREEMENT_ES } from "./pro-agreement-es";
import { TERMS_EN } from "./terms-en";
import { TERMS_ES } from "./terms-es";

/**
 * The legal documents (#638) as i18next resources: the `legal` namespace, one key per document,
 * each the published Markdown text in that language. They are kept as TypeScript template
 * strings, not JSON, so each text reads as written and compares line by line with its source
 * (handoffs/legal/*.md). The English controls; the Spanish is its translation.
 */
export const legalEn = {
  terms: TERMS_EN,
  privacy: PRIVACY_EN,
  proAgreement: PRO_AGREEMENT_EN,
};

export const legalEs: typeof legalEn = {
  terms: TERMS_ES,
  privacy: PRIVACY_ES,
  proAgreement: PRO_AGREEMENT_ES,
};
