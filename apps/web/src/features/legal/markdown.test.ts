import { describe, expect, it } from "vitest";

import { parseInline, parseMarkdown } from "./markdown";

describe("the legal texts' Markdown (#638)", () => {
  it("reads headings, paragraphs, bold runs, lists and rules", () => {
    const blocks = parseMarkdown(
      [
        "# Title",
        "",
        "Intro that runs",
        "on two lines.",
        "",
        "---",
        "",
        "## 1. Section",
        "",
        "**1.1 Rule.** The text.",
        "",
        "- **Item:** one",
        "- two",
        "",
      ].join("\r\n"),
    );

    expect(blocks).toEqual([
      { kind: "heading", level: 1, text: "Title" },
      { kind: "paragraph", content: [{ text: "Intro that runs on two lines.", strong: false }] },
      { kind: "rule" },
      { kind: "heading", level: 2, text: "1. Section" },
      {
        kind: "paragraph",
        content: [
          { text: "1.1 Rule.", strong: true },
          { text: " The text.", strong: false },
        ],
      },
      {
        kind: "list",
        items: [
          [
            { text: "Item:", strong: true },
            { text: " one", strong: false },
          ],
          [{ text: "two", strong: false }],
        ],
      },
    ]);
  });

  it.each([
    ["a deeper heading", "### 1.1"],
    ["a numbered list", "1. first"],
    ["a starred list", "* item"],
    ["a nested list", "- one\n  - two"],
    ["a quote", "> said"],
    ["a table", "| a | b |"],
    ["HTML", "<b>x</b>"],
    ["a link", "See [the terms](/terms)."],
    ["italics", "an *emphasis* here"],
    ["code", "the `code`"],
    ["an unpaired bold marker", "**open"],
    ["a list item on two lines", "- one\ncontinued"],
  ])("throws on %s rather than show stray Markdown", (_, source) => {
    expect(() => parseMarkdown(source)).toThrow();
  });

  it("drops empty runs between bold markers", () => {
    expect(parseInline("**Bold.**")).toEqual([{ text: "Bold.", strong: true }]);
  });
});
