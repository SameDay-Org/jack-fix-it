import type { AppVariant } from "@/features/jobs/config";

import {
  DEFAULT_COUNTRY_CODE,
  DEFAULT_RESEND_SECONDS,
  phoneConfig,
  picksCallingCode,
  PRODUCTION_COUNTRY_CODE,
  readPhoneConfig,
  startingCallingCode,
} from "../config";

describe("readPhoneConfig", () => {
  it("defaults to +1 and the resend wait when nothing is set", () => {
    expect(readPhoneConfig({ countryCode: undefined, resendSeconds: undefined })).toEqual({
      countryCode: DEFAULT_COUNTRY_CODE,
      resendSeconds: DEFAULT_RESEND_SECONDS,
    });
    expect(DEFAULT_COUNTRY_CODE).toBe("+1");
    expect(DEFAULT_RESEND_SECONDS).toBe(30);
  });

  it("reads both values from the environment", () => {
    expect(readPhoneConfig({ countryCode: "+1", resendSeconds: "45" })).toEqual({
      countryCode: "+1",
      resendSeconds: 45,
    });
  });

  it("takes +55 as the default code: a build for Brazil starts there", () => {
    expect(readPhoneConfig({ countryCode: "+55", resendSeconds: undefined }).countryCode).toBe(
      "+55",
    );
  });

  it("refuses a code the app cannot format, or one that is not a calling code", () => {
    for (const countryCode of ["1", "+0", "+1234", "+1a", "+44"]) {
      expect(() => readPhoneConfig({ countryCode, resendSeconds: undefined })).toThrow(
        "EXPO_PUBLIC_PHONE_COUNTRY_CODE",
      );
    }
  });

  it("refuses a resend wait that is not a positive whole number", () => {
    for (const resendSeconds of ["0", "-5", "2.5", "soon"]) {
      expect(() => readPhoneConfig({ countryCode: undefined, resendSeconds })).toThrow(
        "EXPO_PUBLIC_OTP_RESEND_SECONDS",
      );
    }
  });
});

describe("the calling code by build (Cesar, 2026-12-14: production offers only the US +1)", () => {
  it("the production build offers no choice and starts on +1", () => {
    expect(picksCallingCode("production")).toBe(false);
    expect(startingCallingCode("production")).toBe("+1");
    expect(PRODUCTION_COUNTRY_CODE).toBe("+1");
  });

  it.each<[string, AppVariant | null]>([
    ["development", "development"],
    ["preview", "preview"],
    ["a build that names no variant", null],
  ])("%s keeps the choice and starts on the configured code", (_build, variant) => {
    expect(picksCallingCode(variant)).toBe(true);
    expect(startingCallingCode(variant)).toBe(phoneConfig.countryCode);
  });

  it("EXPO_PUBLIC_PHONE_COUNTRY_CODE=+55 still starts the other builds on +55, never production", () => {
    const saved = process.env.EXPO_PUBLIC_PHONE_COUNTRY_CODE;
    process.env.EXPO_PUBLIC_PHONE_COUNTRY_CODE = "+55";
    try {
      jest.isolateModules(() => {
        const config = jest.requireActual<typeof import("../config")>("../config");
        expect(config.phoneConfig.countryCode).toBe("+55");
        expect(config.startingCallingCode("development")).toBe("+55");
        expect(config.startingCallingCode("preview")).toBe("+55");
        expect(config.startingCallingCode(null)).toBe("+55");
        expect(config.startingCallingCode("production")).toBe("+1");
      });
    } finally {
      if (saved === undefined) delete process.env.EXPO_PUBLIC_PHONE_COUNTRY_CODE;
      else process.env.EXPO_PUBLIC_PHONE_COUNTRY_CODE = saved;
    }
  });
});
