import { describe, expect, it } from "vitest";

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
    (document) => {
      for (const locale of ["en", "es"] as const) {
        const text = legalText(document, locale);
        expect(text.version).toBe(VERSIONS[document]);
        expect(text.blocks.length).toBeGreaterThan(10);
      }
    },
  );

  it.each(LEGAL_DOCUMENTS)(
    "%s: the Spanish keeps the English numbering and every number it cites",
    (document) => {
      const english = legalText(document, "en").blocks;
      const spanish = legalText(document, "es").blocks;

      expect(numbering(spanish)).toEqual(numbering(english));
      expect(numbering(english).length).toBeGreaterThan(10);
      // Section references, fee tiers, days and amounts: the same numbers in both.
      expect(references(spanish)).toEqual(references(english));
    },
  );

  it.each(LEGAL_DOCUMENTS)("%s: the Spanish says the English controls", (document) => {
    const spanish = JSON.stringify(legalText(document, "es").blocks);
    expect(spanish).toContain("prevalece la versión en inglés");
  });

  it("gives the three documents one effective date", () => {
    expect(PRIVACY_EFFECTIVE_DATE).toBe(TERMS_EFFECTIVE_DATE);
    expect(PRO_AGREEMENT_EFFECTIVE_DATE).toBe(TERMS_EFFECTIVE_DATE);
    // Either the placeholder Cesar fills before merging, or a real date.
    expect(TERMS_EFFECTIVE_DATE).toMatch(/^(YYYY-MM-DD|\d{4}-\d{2}-\d{2})$/);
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
