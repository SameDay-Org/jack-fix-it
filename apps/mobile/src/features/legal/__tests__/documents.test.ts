import i18n from "@/i18n";

import { LEGAL_LABEL_KEYS, legalKindsFor, legalPageUrl } from "../documents";

describe("legal documents", () => {
  it("gives each document's published page in English and in Spanish", () => {
    expect(legalPageUrl("terms", "en")).toBe("https://johngotit.com/terms");
    expect(legalPageUrl("privacy", "en")).toBe("https://johngotit.com/privacy");
    expect(legalPageUrl("pro_agreement", "en")).toBe("https://johngotit.com/pro-agreement");
    expect(legalPageUrl("terms", "es")).toBe("https://johngotit.com/es/terms");
    expect(legalPageUrl("privacy", "es")).toBe("https://johngotit.com/es/privacy");
    expect(legalPageUrl("pro_agreement", "es")).toBe("https://johngotit.com/es/pro-agreement");
  });

  it("a customer accepts the Terms and the Privacy Policy, a pro also the Pro Agreement", () => {
    expect(legalKindsFor("customer")).toEqual(["terms", "privacy"]);
    expect(legalKindsFor("pro")).toEqual(["terms", "privacy", "pro_agreement"]);
    expect(legalKindsFor("admin")).toEqual(["terms", "privacy"]);
    expect(legalKindsFor("agent")).toEqual(["terms", "privacy"]);
  });

  it("names every kind the API has, in both languages", () => {
    expect(Object.keys(LEGAL_LABEL_KEYS).sort()).toEqual(["privacy", "pro_agreement", "terms"]);
    const names = (lng: "en" | "es") => ({
      terms: i18n.t(LEGAL_LABEL_KEYS.terms, { lng }),
      privacy: i18n.t(LEGAL_LABEL_KEYS.privacy, { lng }),
      pro_agreement: i18n.t(LEGAL_LABEL_KEYS.pro_agreement, { lng }),
    });

    expect(names("en")).toEqual({
      terms: "Terms of Service",
      privacy: "Privacy Policy",
      pro_agreement: "Pro Agreement",
    });
    expect(names("es")).toEqual({
      terms: "Términos de servicio",
      privacy: "Política de privacidad",
      pro_agreement: "Acuerdo para profesionales",
    });
  });
});
