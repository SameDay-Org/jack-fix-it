import { describe, expect, it } from "vitest";

import en from "./locales/en.json";
import es from "./locales/es.json";
import { legalEn, legalEs } from "./locales/legal";

function flatten(value: unknown, prefix = ""): Record<string, unknown> {
  if (typeof value !== "object" || value === null) return { [prefix]: value };
  return Object.entries(value).reduce<Record<string, unknown>>(
    (entries, [key, child]) => ({
      ...entries,
      ...flatten(child, prefix ? `${prefix}.${key}` : key),
    }),
    {},
  );
}

describe("locale catalogs", () => {
  it("es has exactly the same keys as en", () => {
    expect(Object.keys(flatten(es)).sort()).toEqual(Object.keys(flatten(en)).sort());
  });

  it("a sentence takes the same values in en and es (#857)", () => {
    const places = (catalog: object) =>
      Object.entries(flatten(catalog)).map(([key, text]) =>
        [key, ...(String(text).match(/\{\{.*?\}\}/g) ?? []).sort()].join(" "),
      );
    // One that is spelled in another way stays on the page as it is: "Deactivate {{nombre}}?".
    expect(places(es).sort()).toEqual(places(en).sort());
    expect(places(en)).toContain("admin.agents.setPassword.title {{name}}");
  });

  it("a quote is a 'cotización' in Spanish, never a 'presupuesto': the legal documents too (#956, #967)", () => {
    const says = (catalog: object, word: RegExp) =>
      Object.entries(flatten(catalog)).flatMap(([key, text]) =>
        word.test(String(text)) ? [key] : [],
      );
    expect(says(es, /presupuest/i)).toEqual([]);
    // The three legal documents said it until their third version (#967). A word changed there
    // is a new version of that document: an account accepts a version.
    expect(says(legalEs, /presupuest/i)).toEqual([]);
    // Not for want of the subject: each of the three speaks of quotes.
    expect(says(legalEs, /cotizaci/i)).toEqual(
      expect.arrayContaining(["privacy", "proAgreement", "terms"]),
    );
  });

  it("the legal namespace has the same keys in en and es (#638)", () => {
    expect(Object.keys(flatten(legalEs)).sort()).toEqual(Object.keys(flatten(legalEn)).sort());
    expect(Object.keys(legalEn).sort()).toEqual([
      "deleteAccount",
      "privacy",
      "proAgreement",
      "terms",
    ]);
  });

  it.each([
    ["en", en],
    ["es", es],
    ["legal en", legalEn],
    ["legal es", legalEs],
  ])("%s has no empty strings", (_, catalog) => {
    for (const [key, text] of Object.entries(flatten(catalog))) {
      expect(text, key).toEqual(expect.stringMatching(/\S/));
    }
  });
});
