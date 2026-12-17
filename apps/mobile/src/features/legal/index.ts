export {
  documentsLeft,
  recordConsent,
  termsFailure,
  termsQueryKey,
  termsQueryOptions,
  TermsStillRequired,
  useAcceptTerms,
  useRecordConsent,
} from "./api";
export type { Acceptance, Consent, TermsFailure } from "./api";
export { LEGAL_LABEL_KEYS, legalKindsFor, legalPageUrl } from "./documents";
export type { LegalKind } from "./documents";
export { useOpenLegalPage } from "./useOpenLegalPage";
