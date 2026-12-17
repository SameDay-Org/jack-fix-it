import type { AppVariant } from "@/features/jobs/config";

import { CALLING_CODES, isCallingCode, type CallingCode } from "./phoneNumber";

/** Phone verification settings, read once at startup. The server stays the authority on both. */
export type PhoneConfig = {
  /**
   * The calling code the phone step starts on, like `+1`; the person can pick another one. The
   * production build ignores it: see `startingCallingCode`.
   */
  readonly countryCode: CallingCode;
  /** How long "Resend code" waits after a code was sent, in seconds. */
  readonly resendSeconds: number;
};

/** Digits in an SMS code: Twilio Verify's default length, which the server's service uses. */
export const CODE_LENGTH = 6;

export const DEFAULT_COUNTRY_CODE: CallingCode = "+1";
export const DEFAULT_RESEND_SECONDS = 30;

type RawConfig = { countryCode: string | undefined; resendSeconds: string | undefined };

/** Validates the raw environment values. Pure, so tests can cover every branch. */
export function readPhoneConfig({ countryCode, resendSeconds }: RawConfig): PhoneConfig {
  const code = countryCode || DEFAULT_COUNTRY_CODE;
  if (!isCallingCode(code)) {
    throw new Error(
      `EXPO_PUBLIC_PHONE_COUNTRY_CODE must be one of the calling codes the app formats: ${CALLING_CODES.join(", ")}`,
    );
  }
  const seconds = resendSeconds ? Number(resendSeconds) : DEFAULT_RESEND_SECONDS;
  if (!Number.isInteger(seconds) || seconds <= 0) {
    throw new Error("EXPO_PUBLIC_OTP_RESEND_SECONDS must be a positive whole number");
  }
  return { countryCode: code, resendSeconds: seconds };
}

// Literal `process.env.EXPO_PUBLIC_*` reads: Metro inlines them at build time.
export const phoneConfig: PhoneConfig = readPhoneConfig({
  countryCode: process.env.EXPO_PUBLIC_PHONE_COUNTRY_CODE,
  resendSeconds: process.env.EXPO_PUBLIC_OTP_RESEND_SECONDS,
});

/** The one calling code the production build offers: the US (Cesar, 2026-12-14). */
export const PRODUCTION_COUNTRY_CODE: CallingCode = "+1";

/**
 * Whether the phone step lets the person pick the calling code. The production build offers only
 * the US +1, so it shows no choice; development, preview and a build that names no variant keep it.
 */
export const picksCallingCode = (variant: AppVariant | null): boolean => variant !== "production";

/**
 * The calling code the phone step starts on: +1 in the production build, else `configured`
 * (`phoneConfig.countryCode`, from EXPO_PUBLIC_PHONE_COUNTRY_CODE).
 */
export const startingCallingCode = (
  variant: AppVariant | null,
  configured: CallingCode,
): CallingCode => (picksCallingCode(variant) ? configured : PRODUCTION_COUNTRY_CODE);
