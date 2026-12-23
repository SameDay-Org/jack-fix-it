import { describe, expect, it } from "vitest";

import { locales } from "@/i18n/config";
import { getT } from "@/i18n/server";

import { boardWords } from "./messages";
import { translator } from "./words";

const VALUES = {
  name: "Dana Lee",
  city: "Fort Lauderdale",
  category: "Plumbing",
  code: "JF-000101",
  age: "3 h",
  document: "License",
  brand: "John Got It",
};
const COUNTS = [0, 1, 2, 5, 21, 1_000_000];
/** A catalog key without its plural form: what the board asks for. */
const asked = (key: string) => key.replace(/_(zero|one|two|few|many|other)$/, "");

describe("the board's words in the browser (#778)", () => {
  it("are the server's own: every sentence, at every count, in both languages", async () => {
    for (const locale of locales) {
      const typed = await getT(locale);
      // The catalog's keys are typed; here they come from the catalog itself.
      const server = (key: string, values: Record<string, string | number>) =>
        typed(key as never, values);
      const browser = translator(boardWords(locale), locale);
      const keys = new Set(Object.keys(boardWords(locale)).map(asked));
      expect(keys.size).toBeGreaterThan(60);
      for (const key of keys) {
        expect(browser(key, VALUES), `${locale} ${key}`).toBe(server(key, VALUES));
        for (const count of COUNTS) {
          const values = { ...VALUES, count };
          expect(browser(key, values), `${locale} ${key} ${count}`).toBe(server(key, values));
        }
      }
    }
  });

  it("are only the board's branches of the catalog, the same keys in both languages", () => {
    const keys = Object.keys(boardWords("en"));
    expect(Object.keys(boardWords("es"))).toEqual(keys);
    expect(
      keys.every((key) => /^admin\.(home|pros\.documentType|support\.topic)\./.test(key)),
    ).toBe(true);
    expect(keys).toContain("admin.home.summary_many");
    expect(keys).toContain("admin.support.topic.job");
  });

  it("show a key the page did not give as it is, and fill a name as plain text", () => {
    const t = translator({ "a.b": "Hi {{name}}" }, "en");
    expect(t("a.missing")).toBe("a.missing");
    expect(t("a.b", { name: "<b>Sam</b>" })).toBe("Hi <b>Sam</b>");
    // Filled in once: a value is never read as a placeholder, nor as a pattern.
    expect(t("a.b", { name: "{{count}} {{name}}", count: 3 })).toBe("Hi {{count}} {{name}}");
    expect(t("a.b", { name: "$& $1 $$ \\1" })).toBe("Hi $& $1 $$ \\1");
  });
});
