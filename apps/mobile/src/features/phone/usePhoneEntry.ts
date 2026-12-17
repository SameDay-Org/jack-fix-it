import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AccessibilityInfo } from "react-native";

import { isCurrentGeneration, SessionExpiredError, sessionGeneration } from "@/api";
import { appVariant } from "@/features/jobs/config";

import { sendCode } from "./api";
import { phoneConfig, startingCallingCode } from "./config";
import { describePhoneFailure } from "./errors";
import { startCodeStep } from "./phoneFlow";
import {
  editNationalDigits,
  fitNational,
  formatNational,
  isValidNational,
  toE164,
  type CallingCode,
} from "./phoneNumber";
import { useUnmountSignal } from "./useUnmountSignal";

export type PhoneEntry = {
  /**
   * The calling code picked: `startingCallingCode` (+1 in the production build, which offers no
   * other) until the person picks another one.
   */
  countryCode: CallingCode;
  /** Another calling code: the digits typed stay, as many as a number with it has. */
  setCountryCode: (code: CallingCode) => void;
  /** What the field shows: the national number formatted as typed. */
  text: string;
  /**
   * The field's new text. One that names another calling code (a pasted `+55 …` while +1 is
   * picked) is refused with the invalid-number message, and the field keeps its number.
   */
  setText: (next: string) => void;
  error: string | null;
  sending: boolean;
  /** Checks the number on the device, then asks for a code; `onSent` runs once it is on its way. */
  submit: () => Promise<void>;
};

/**
 * The phone step: a calling code (+1 or +55; only +1 in the production build) and the national
 * number, formatted as it is typed in that code's format, checked on the device, sent as E.164. The
 * number is never logged; it leaves this hook only in the request and in the flow store. Leaving
 * the screen cancels the request, and a late answer neither opens the code step nor says anything.
 */
/** What a number the device refuses is told, per calling code: each says what a number has. */
const INVALID_NUMBER = {
  "+1": "phone.errors.invalidNumber",
  "+55": "phone.errors.invalidNumberBr",
} as const satisfies Record<CallingCode, string>;

export function usePhoneEntry(onSent: (generation: number) => void): PhoneEntry {
  const { t } = useTranslation();
  const [countryCode, pickCountryCode] = useState<CallingCode>(() =>
    startingCallingCode(appVariant, phoneConfig.countryCode),
  );
  const [digits, setDigits] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const unmountSignal = useUnmountSignal();
  // `sending` is render state; the ref closes the gap between two taps in the same turn.
  const inFlight = useRef(false);

  const fail = (message: string) => {
    setError(message);
    AccessibilityInfo.announceForAccessibility(message);
  };

  const text = formatNational(digits, countryCode);
  const setText = (next: string) => {
    const edited = editNationalDigits(text, next, countryCode);
    if (edited === null) {
      // A number with another calling code: the field keeps its number and says what it takes.
      fail(t(INVALID_NUMBER[countryCode]));
      return;
    }
    setDigits(edited);
    setError(null);
  };
  const setCountryCode = (code: CallingCode) => {
    if (inFlight.current || code === countryCode) return;
    pickCountryCode(code);
    setDigits(fitNational(digits, code));
    setError(null);
  };

  const submit = async () => {
    if (inFlight.current) return;
    if (!isValidNational(digits, countryCode)) {
      fail(t(INVALID_NUMBER[countryCode]));
      return;
    }
    const signal = unmountSignal();
    // The session the code is sent for: the caller pins the code's check to it.
    const generation = sessionGeneration();
    inFlight.current = true;
    setSending(true);
    try {
      const phone = toE164(countryCode, digits);
      await sendCode(phone, signal, generation);
      if (signal.aborted) return; // the user left: this flow is over
      if (!isCurrentGeneration(generation)) return; // sent for a session that is gone
      startCodeStep(phone, generation);
      onSent(generation);
    } catch (failure) {
      if (signal.aborted) return;
      // The session ended meanwhile: the gate is taking the user to welcome, nothing to say here.
      if (!(failure instanceof SessionExpiredError)) fail(t(describePhoneFailure(failure)));
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setSending(false);
    }
  };

  return { countryCode, setCountryCode, text, setText, error, sending, submit };
}
