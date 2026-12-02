/**
 * Phone numbers for the calling codes the app can format: +1 (the US, the North American
 * Numbering Plan) and +55 (Brazil). For each, the national digits, their display as typed, a check
 * on the device and E.164 for the API. The server stays the authority on which codes it accepts;
 * another country needs its own rules here, not a parameter.
 */

/** The calling codes a person can pick; the default is `phoneConfig.countryCode`. */
export const CALLING_CODES = ["+1", "+55"] as const;

export type CallingCode = (typeof CALLING_CODES)[number];

export const isCallingCode = (code: string): code is CallingCode =>
  (CALLING_CODES as readonly string[]).includes(code);

type NumberPlan = {
  /** How many national digits a full number has, the longest last. */
  lengths: readonly number[];
  /** A complete, well-formed national number. */
  valid: RegExp;
  /** The national number built up as the digits arrive. */
  format: (digits: string) => string;
};

/** US: area code (3) and exchange (3) starting with 2-9, then the line (4): `(555) 123-4567`. */
function formatUs(digits: string): string {
  if (digits.length === 0) return "";
  const area = digits.slice(0, 3);
  const exchange = digits.slice(3, 6);
  const line = digits.slice(6, 10);
  if (digits.length <= 3) return `(${area}`;
  if (digits.length <= 6) return `(${area}) ${exchange}`;
  return `(${area}) ${exchange}-${line}`;
}

/**
 * Brazil: a two-digit area code (DDD), then a mobile number (9 digits, starting with 9) or a
 * landline (8 digits): `(11) 91234-5678`, `(11) 3123-4567`. A number starting with 9 is split 5-4
 * from its first digits, so the dash does not jump while a mobile number is typed.
 */
function formatBr(digits: string): string {
  if (digits.length === 0) return "";
  const area = digits.slice(0, 2);
  if (digits.length <= 2) return `(${area}`;
  const rest = digits.slice(2);
  const head = rest.startsWith("9") || digits.length === 11 ? 5 : 4;
  if (rest.length <= head) return `(${area}) ${rest}`;
  return `(${area}) ${rest.slice(0, head)}-${rest.slice(head)}`;
}

const PLANS: Record<CallingCode, NumberPlan> = {
  "+1": { lengths: [10], valid: /^[2-9][0-9]{2}[2-9][0-9]{6}$/, format: formatUs },
  "+55": {
    lengths: [10, 11],
    valid: /^[1-9]{2}(?:9[0-9]{8}|[2-9][0-9]{7})$/,
    format: formatBr,
  },
};

const maxLength = (countryCode: CallingCode): number => {
  const { lengths } = PLANS[countryCode];
  return lengths[lengths.length - 1];
};

const digitsOf = (text: string): string => text.replace(/[^0-9]/g, "");

/**
 * The national digits in what was typed, pasted or autofilled: separators dropped, the calling
 * code removed when the text carries it (`+1 555…`, or more digits than a number has, starting
 * with it), at most a full number's digits.
 */
export function nationalDigits(text: string, countryCode: CallingCode): string {
  const longest = maxLength(countryCode);
  const codeDigits = digitsOf(countryCode);
  let digits = digitsOf(text);
  const withCode = text.trim().startsWith("+") || digits.length > longest;
  if (withCode && digits.startsWith(codeDigits)) digits = digits.slice(codeDigits.length);
  return digits.slice(0, longest);
}

/** The national number as typed so far: `(555) 123-4`, `(11) 91234-5`. */
export const formatNational = (digits: string, countryCode: CallingCode): string =>
  PLANS[countryCode].format(digits);

/**
 * The digits after an edit of the formatted field. Deleting only a separator (a parenthesis, the
 * space or the dash: one character fewer, the same digits) would re-format to the same text and
 * trap the cursor, so it deletes the digit before that separator instead. Any other edit, an
 * autofill or a paste included, is taken as it is.
 */
export function editNationalDigits(
  previous: string,
  next: string,
  countryCode: CallingCode,
): string {
  const before = digitsOf(previous);
  const after = nationalDigits(next, countryCode);
  const deletedSeparator = next.length === previous.length - 1 && after === before;
  if (!deletedSeparator) return after;
  let at = 0; // where the one deleted character was
  while (at < next.length && previous[at] === next[at]) at += 1;
  const digitsBefore = digitsOf(previous.slice(0, at)).length;
  if (digitsBefore === 0) return after;
  return after.slice(0, digitsBefore - 1) + after.slice(digitsBefore);
}

/**
 * A complete, well-formed number for the calling code. US: 10 digits, area code and exchange
 * starting with 2-9. Brazil: an area code of two digits 1-9, then 9 digits starting with 9 (a
 * mobile) or 8 digits starting with 2-9 (a landline).
 */
export const isValidNational = (digits: string, countryCode: CallingCode): boolean =>
  PLANS[countryCode].valid.test(digits);

/** The digits that still fit a number with this calling code, once the person switches to it. */
export const fitNational = (digits: string, countryCode: CallingCode): string =>
  digits.slice(0, maxLength(countryCode));

/** `+15551234567`, `+5511912345678`: what the API takes. */
export const toE164 = (countryCode: CallingCode, digits: string): string =>
  `${countryCode}${digits}`;

/**
 * An E.164 number in its national format behind its calling code, `+1 (415) 555-0123` or
 * `+55 (11) 91234-5678`, when the code is one the app formats and the digits are as many as a
 * full number has; anything else as given.
 */
export function formatE164(phone: string): string {
  for (const code of CALLING_CODES) {
    if (!phone.startsWith(code)) continue;
    const national = phone.slice(code.length);
    if (/^[0-9]+$/.test(national) && PLANS[code].lengths.includes(national.length)) {
      return `${code} ${formatNational(national, code)}`;
    }
  }
  return phone;
}
