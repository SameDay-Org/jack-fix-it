import {
  CALLING_CODES,
  editNationalDigits,
  fitNational,
  formatE164,
  formatNational,
  isCallingCode,
  isValidNational,
  nationalDigits,
  toE164,
} from "../phoneNumber";

describe("phone number formatter: +1 (US), unchanged", () => {
  it("formats the national number as it is typed", () => {
    const typed = "4155550123";
    const shown = Array.from(typed, (_, index) => formatNational(typed.slice(0, index + 1), "+1"));
    expect(shown).toEqual([
      "(4",
      "(41",
      "(415",
      "(415) 5",
      "(415) 55",
      "(415) 555",
      "(415) 555-0",
      "(415) 555-01",
      "(415) 555-012",
      "(415) 555-0123",
    ]);
    expect(formatNational("", "+1")).toBe("");
  });

  it("+1 and 5551234567 show (555) 123-4567 and are refused as before (exchange 1xx)", () => {
    const digits = nationalDigits("5551234567", "+1");
    expect(formatNational(digits, "+1")).toBe("(555) 123-4567");
    // Develop refused it too: a NANP exchange starts with 2-9. A valid one goes out as E.164.
    expect(isValidNational(digits, "+1")).toBe(false);
    expect(isValidNational("5552345678", "+1")).toBe(true);
    expect(toE164("+1", "5552345678")).toBe("+15552345678");
  });

  it("strips everything but digits, and stops at ten", () => {
    expect(nationalDigits("(415) 555-0123", "+1")).toBe("4155550123");
    expect(nationalDigits("415.555.0123 ext", "+1")).toBe("4155550123");
    expect(nationalDigits("415555012399", "+1")).toBe("4155550123");
  });

  it("drops the calling code an autofill or a paste brings along", () => {
    expect(nationalDigits("+1 415 555 0123", "+1")).toBe("4155550123");
    expect(nationalDigits("+14155550123", "+1")).toBe("4155550123");
    expect(nationalDigits("14155550123", "+1")).toBe("4155550123");
    // Ten digits that happen to start with 1 are not a calling code.
    expect(nationalDigits("1415555012", "+1")).toBe("1415555012");
  });

  it("deleting a separator deletes the digit before it, so the cursor never sticks", () => {
    expect(editNationalDigits("(415) 555", "(415) 55", "+1")).toBe("41555");
    expect(editNationalDigits("(415) 5", "(415) ", "+1")).toBe("415");
    // The dash deleted mid-text: the digit before it goes (the 5), not the last one.
    expect(editNationalDigits("(415) 555-0", "(415) 5550", "+1")).toBe("415550");
    expect(editNationalDigits("(415) 555-0123", "(415) 5550123", "+1")).toBe("415550123");
    expect(editNationalDigits("(415", "(4156", "+1")).toBe("4156");
  });

  it("an autofill or paste of the same number is taken as it is, never as a deleted separator", () => {
    expect(editNationalDigits("(415) 555-0123", "+14155550123", "+1")).toBe("4155550123");
    expect(editNationalDigits("(415) 555-0123", "4155550123", "+1")).toBe("4155550123");
  });

  it("an 11th digit typed into a full US number leaves it as it was", () => {
    expect(editNationalDigits("(415) 555-0123", "(415) 555-01239", "+1")).toBe("4155550123");
  });

  it("builds E.164 from the calling code and the ten digits", () => {
    expect(toE164("+1", "4155550123")).toBe("+14155550123");
  });

  it("accepts a complete US number and rejects short or malformed input", () => {
    expect(isValidNational("4155550123", "+1")).toBe(true);
    expect(isValidNational("415555012", "+1")).toBe(false); // short
    expect(isValidNational("", "+1")).toBe(false);
    expect(isValidNational("1155550123", "+1")).toBe(false); // area code starts with 1
    expect(isValidNational("4151550123", "+1")).toBe(false); // exchange starts with 1
  });
});

describe("phone number formatter: +55 (Brazil)", () => {
  it("+55 and 11912345678 show (11) 91234-5678 and send +5511912345678", () => {
    const digits = nationalDigits("11912345678", "+55");
    expect(formatNational(digits, "+55")).toBe("(11) 91234-5678");
    expect(isValidNational(digits, "+55")).toBe(true);
    expect(toE164("+55", digits)).toBe("+5511912345678");
  });

  it("formats a mobile number as it is typed, the dash never moving", () => {
    const typed = "11912345678";
    const shown = Array.from(typed, (_, index) => formatNational(typed.slice(0, index + 1), "+55"));
    expect(shown).toEqual([
      "(1",
      "(11",
      "(11) 9",
      "(11) 91",
      "(11) 912",
      "(11) 9123",
      "(11) 91234",
      "(11) 91234-5",
      "(11) 91234-56",
      "(11) 91234-567",
      "(11) 91234-5678",
    ]);
  });

  it("an 8-digit number (a landline) shows (11) 3123-4567 and is accepted", () => {
    const digits = nationalDigits("1131234567", "+55");
    expect(formatNational(digits, "+55")).toBe("(11) 3123-4567");
    expect(isValidNational(digits, "+55")).toBe(true);
    expect(toE164("+55", digits)).toBe("+551131234567");
  });

  it("a 12th digit is not taken: the number stops at 11 digits", () => {
    expect(nationalDigits("119123456789", "+55")).toBe("11912345678");
    expect(editNationalDigits("(11) 91234-5678", "(11) 91234-56789", "+55")).toBe("11912345678");
  });

  it("a 12th digit typed after area code 55 keeps the number: that 55 is the area code (#651 B1)", () => {
    // At the end of the number or anywhere in it, the key is dropped and the 11 digits stay.
    expect(editNationalDigits("(55) 91234-5678", "(55) 91234-56789", "+55")).toBe("55912345678");
    expect(editNationalDigits("(55) 91234-5678", "(55) 912394-5678", "+55")).toBe("55912345678");
    // A paste or an autofill still drops the calling code it brings along.
    expect(editNationalDigits("(55) 91234-5678", "+55 55 91234-5678", "+55")).toBe("55912345678");
    expect(editNationalDigits("", "5555912345678", "+55")).toBe("55912345678");
  });

  it("drops +55 when an autofill or a paste brings it along", () => {
    expect(nationalDigits("+55 11 91234-5678", "+55")).toBe("11912345678");
    expect(nationalDigits("5511912345678", "+55")).toBe("11912345678");
  });

  it("deleting a separator deletes the digit before it, as for +1", () => {
    expect(editNationalDigits("(11) 91234-5", "(11) 912345", "+55")).toBe("1191235");
    expect(editNationalDigits("(11) 9", "(11) ", "+55")).toBe("11");
  });

  it("rejects incomplete or malformed numbers", () => {
    expect(isValidNational("119123456", "+55")).toBe(false); // short
    expect(isValidNational("1181234567", "+55")).toBe(true); // 8 digits from 2-9
    expect(isValidNational("1112345678", "+55")).toBe(false); // 8 digits starting with 1
    expect(isValidNational("11812345678", "+55")).toBe(false); // 9 digits not starting with 9
    expect(isValidNational("01912345678", "+55")).toBe(false); // area code with a 0
    expect(isValidNational("10912345678", "+55")).toBe(false);
  });
});

describe("a paste or an autofill with a calling code (#705)", () => {
  it("a pasted +1 number loses its +1 and keeps its ten digits", () => {
    expect(editNationalDigits("", "+1 (415) 555-0123", "+1")).toBe("4155550123");
    expect(editNationalDigits("(212) 555-0199", "+1 415 555 0123", "+1")).toBe("4155550123");
  });

  it("a pasted number with another calling code is refused, never read as a US number", () => {
    // Read as digits it was (554) 791-2345: the 55 of Brazil's code became the area code.
    expect(editNationalDigits("", "+55 47 91234-5678", "+1")).toBeNull();
    expect(editNationalDigits("(415) 555-0123", "+5547912345678", "+1")).toBeNull();
    expect(editNationalDigits("", "+44 20 7946 0958", "+1")).toBeNull();
  });

  it("plain digits are read as the national number, as before", () => {
    expect(editNationalDigits("", "4155550123", "+1")).toBe("4155550123");
    expect(editNationalDigits("", "(415) 555-0123", "+1")).toBe("4155550123");
  });

  it("+55 picked: its own code is dropped, another one is refused", () => {
    expect(editNationalDigits("", "+55 47 91234-5678", "+55")).toBe("47912345678");
    expect(editNationalDigits("", "+1 415 555 0123", "+55")).toBeNull();
  });

  it("a lone + names no code: nothing is refused", () => {
    expect(editNationalDigits("", "+", "+1")).toBe("");
  });
});

describe("calling codes", () => {
  it("are +1 and +55, nothing else", () => {
    expect(CALLING_CODES).toEqual(["+1", "+55"]);
    expect(isCallingCode("+55")).toBe(true);
    expect(isCallingCode("+44")).toBe(false);
  });

  it("switching the code keeps the digits that fit a number with it", () => {
    expect(fitNational("11912345678", "+1")).toBe("1191234567");
    expect(fitNational("4155550123", "+55")).toBe("4155550123");
  });

  it("shows a stored E.164 number in its own national format behind its calling code", () => {
    expect(formatE164("+14155550123")).toBe("+1 (415) 555-0123");
    expect(formatE164("+5511912345678")).toBe("+55 (11) 91234-5678");
    expect(formatE164("+551131234567")).toBe("+55 (11) 3123-4567");
    expect(formatE164("+447700900123")).toBe("+447700900123");
  });
});
