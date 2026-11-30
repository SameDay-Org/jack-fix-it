import { legalText, LEGAL_DOCUMENT_IDS, publicLegalUrl } from "../documents";
import { parseLegalText, runsOf } from "../parse";

const sectionNumbers = (text: string) => [...text.matchAll(/^## (\d+)\./gm)].map((m) => m[1]);
const clauseNumbers = (text: string) => [...text.matchAll(/\*\*(\d+\.\d+)/g)].map((m) => m[1]);

describe("publicLegalUrl", () => {
  it.each([
    ["terms", "en", "https://johngotit.com/terms"],
    ["privacy", "en", "https://johngotit.com/privacy"],
    ["proAgreement", "en", "https://johngotit.com/pro-agreement"],
    ["terms", "es", "https://johngotit.com/es/terms"],
    ["privacy", "es", "https://johngotit.com/es/privacy"],
    ["proAgreement", "es", "https://johngotit.com/es/pro-agreement"],
  ] as const)("%s in %s is %s", (id, language, url) => {
    expect(publicLegalUrl(id, language)).toBe(url);
  });

  it("takes the origin it is given, without a trailing slash", () => {
    expect(publicLegalUrl("terms", "en", "https://site.test/")).toBe("https://site.test/terms");
  });
});

describe("parseLegalText", () => {
  it("reads titles, headings, rules, items and paragraphs, keeping bold runs", () => {
    const blocks = parseLegalText(
      ["# Title", "", "## 1. Heading", "---", "- **Account:** a name", "Plain **bold** text."].join(
        "\n",
      ),
    );
    expect(blocks).toEqual([
      { kind: "title", runs: [{ text: "Title", bold: false }] },
      { kind: "heading", runs: [{ text: "1. Heading", bold: false }] },
      { kind: "rule" },
      {
        kind: "item",
        runs: [
          { text: "Account:", bold: true },
          { text: " a name", bold: false },
        ],
      },
      {
        kind: "paragraph",
        runs: [
          { text: "Plain ", bold: false },
          { text: "bold", bold: true },
          { text: " text.", bold: false },
        ],
      },
    ]);
  });

  it("drops empty runs", () => {
    expect(runsOf("**Only bold**")).toEqual([{ text: "Only bold", bold: true }]);
  });
});

describe("the legal texts", () => {
  it.each(LEGAL_DOCUMENT_IDS)("%s has the same sections and clauses in both languages", (id) => {
    const en = legalText(id, "en");
    const es = legalText(id, "es");
    expect(sectionNumbers(es)).toEqual(sectionNumbers(en));
    expect(clauseNumbers(es)).toEqual(clauseNumbers(en));
    expect(sectionNumbers(en).length).toBeGreaterThan(0);
  });

  it.each(LEGAL_DOCUMENT_IDS)("%s names the same version in both languages", (id) => {
    const version = (text: string) => text.match(/\*\*(?:Version|Versión):\*\* (\S+)/)?.[1];
    expect(version(legalText(id, "es"))).toBe(version(legalText(id, "en")));
    expect(version(legalText(id, "en"))).toMatch(/-v\d+$/);
  });

  it.each(LEGAL_DOCUMENT_IDS)("%s has balanced bold markers and no table or quote", (id) => {
    for (const language of ["en", "es"] as const) {
      for (const line of legalText(id, language).split("\n")) {
        expect(line.split("**").length % 2).toBe(1);
        expect(line.startsWith("|") || line.startsWith(">")).toBe(false);
      }
    }
  });

  it("the Terms have twenty sections, and the Spanish says the English controls", () => {
    expect(sectionNumbers(legalText("terms", "en"))).toHaveLength(20);
    expect(legalText("terms", "es")).toContain("Prevalece la versión en inglés");
  });

  it("is the version-locked texts, not the old draft", () => {
    expect(legalText("terms", "en")).not.toMatch(/DRAFT FOR REVIEW|NOT IN FORCE/);
  });
});
