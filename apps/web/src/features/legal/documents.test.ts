import { createInstance } from "i18next";
import { describe, expect, it } from "vitest";

import type { Locale } from "@/i18n/config";
import { legalEn, legalEs } from "@/i18n/locales/legal";
import { getT } from "@/i18n/server";

import {
  LEGAL_DOCUMENTS,
  PRIVACY_EFFECTIVE_DATE,
  PRIVACY_VERSION,
  PRO_AGREEMENT_EFFECTIVE_DATE,
  PRO_AGREEMENT_VERSION,
  TERMS_EFFECTIVE_DATE,
  TERMS_VERSION,
  type LegalDocument,
  formatEffectiveDate,
  legalText,
} from "./documents";
import type { Block } from "./markdown";

const VERSIONS: Record<LegalDocument, string> = {
  terms: TERMS_VERSION,
  privacy: PRIVACY_VERSION,
  proAgreement: PRO_AGREEMENT_VERSION,
};

/** A document as the site reads it: through the translator for that language. */
async function read(document: LegalDocument, locale: Locale) {
  return legalText(await getT(locale), document);
}

/** A text's numbering: each section heading's number and each numbered rule's, in order. */
function numbering(blocks: Block[]): string[] {
  return blocks.flatMap((block) => {
    if (block.kind === "heading") return [`§${block.text.split(".")[0]}`];
    if (block.kind !== "paragraph" || !block.content[0]?.strong) return [];
    const number = /^\d+\.\d+/.exec(block.content[0].text);
    return number ? [number[0]] : [];
  });
}

/** Every "Section 7.2" (or "Sección 7.2") the text refers to. */
function references(blocks: Block[]): string[] {
  const text = JSON.stringify(blocks);
  return [...text.matchAll(/\b\d+(?:\.\d+)?\b/g)].map((match) => match[0]).sort();
}

describe("the published legal texts (#638)", () => {
  it.each(LEGAL_DOCUMENTS)(
    "%s: each language opens with the version the site declares",
    async (document) => {
      for (const locale of ["en", "es"] as const) {
        const text = await read(document, locale);
        expect(text.version).toBe(VERSIONS[document]);
        expect(text.blocks.length).toBeGreaterThan(10);
      }
    },
  );

  it("publishes the third version of each (#967), the one the API asks accounts to accept", () => {
    // apps/api/app/config.py names the same three: TERMS_VERSION_IN_FORCE and its siblings.
    expect(VERSIONS).toEqual({
      terms: "terms-v3",
      privacy: "privacy-v3",
      proAgreement: "pro-agreement-v3",
    });
  });

  it.each(LEGAL_DOCUMENTS)(
    "%s: the Spanish keeps the English numbering and every number it cites",
    async (document) => {
      const english = (await read(document, "en")).blocks;
      const spanish = (await read(document, "es")).blocks;

      expect(numbering(spanish)).toEqual(numbering(english));
      expect(numbering(english).length).toBeGreaterThan(10);
      // Section references, fee tiers, days and amounts: the same numbers in both.
      expect(references(spanish)).toEqual(references(english));
    },
  );

  it.each(LEGAL_DOCUMENTS)("%s: the Spanish says the English controls", async (document) => {
    const spanish = JSON.stringify((await read(document, "es")).blocks);
    expect(spanish).toContain("prevalece la versión en inglés");
  });

  it("gives the three documents one effective date", () => {
    expect(PRIVACY_EFFECTIVE_DATE).toBe(TERMS_EFFECTIVE_DATE);
    expect(PRO_AGREEMENT_EFFECTIVE_DATE).toBe(TERMS_EFFECTIVE_DATE);
    // The date the owner set: a real day, which the pages spell out in each language.
    expect(TERMS_EFFECTIVE_DATE).toBe("2026-12-26");
    expect(formatEffectiveDate(TERMS_EFFECTIVE_DATE, "en")).toBe("December 26, 2026");
    expect(formatEffectiveDate(TERMS_EFFECTIVE_DATE, "es")).toBe("26 de diciembre de 2026");
  });
});

describe("the legal texts come through i18next (#638)", () => {
  const CASES = LEGAL_DOCUMENTS.flatMap((document) =>
    (["en", "es"] as const).map((locale) => [document, locale] as const),
  );

  it.each(CASES)("the translator gives %s in %s as published", async (document, locale) => {
    const t = await getT(locale);
    expect(t(document, { ns: "legal" })).toBe({ en: legalEn, es: legalEs }[locale][document]);
  });

  it("reads the document the translator gives it", async () => {
    const markdown = `# A Title

**Version:** ${TERMS_VERSION}
**Effective:** in the app

## 1. One

Body.
`;
    const t = await createInstance().init({
      lng: "en",
      resources: { en: { legal: { terms: markdown } } },
    });

    const text = legalText(t, "terms");

    expect(text.title).toBe("A Title");
    expect(text.blocks).toEqual([
      { kind: "heading", level: 2, text: "1. One" },
      { kind: "paragraph", content: [{ text: "Body.", strong: false }] },
    ]);
  });
});

describe("the effective date", () => {
  it("reads in each language", () => {
    expect(formatEffectiveDate("2026-12-01", "en")).toBe("December 1, 2026");
    expect(formatEffectiveDate("2026-12-01", "es")).toBe("1 de diciembre de 2026");
  });

  it.each(["YYYY-MM-DD", "2026-02-30", "1 Dec 2026"])("shows %s as it is: not a date", (value) => {
    expect(formatEffectiveDate(value, "en")).toBe(value);
  });
});
