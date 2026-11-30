/** A run of text; `bold` marks the `**...**` spans of the Markdown. */
export type LegalRun = { text: string; bold: boolean };

export type LegalBlock =
  | { kind: "title"; runs: LegalRun[] }
  | { kind: "heading"; runs: LegalRun[] }
  | { kind: "paragraph"; runs: LegalRun[] }
  | { kind: "item"; runs: LegalRun[] }
  | { kind: "rule" };

/**
 * The legal texts' Markdown, read as the few blocks they use: `#` title, `##` section heading,
 * `- ` list item, `---` rule, and everything else a paragraph. Inline `**bold**` is kept as runs.
 * Nothing else in Markdown is used by these texts, so nothing else is read.
 */
export function parseLegalText(markdown: string): LegalBlock[] {
  return markdown
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
    .map((line): LegalBlock => {
      if (line === "---") return { kind: "rule" };
      if (line.startsWith("## ")) return { kind: "heading", runs: runsOf(line.slice(3)) };
      if (line.startsWith("# ")) return { kind: "title", runs: runsOf(line.slice(2)) };
      if (line.startsWith("- ")) return { kind: "item", runs: runsOf(line.slice(2)) };
      return { kind: "paragraph", runs: runsOf(line) };
    });
}

/** Splits on `**`: odd pieces are bold. Empty pieces are dropped. */
export function runsOf(text: string): LegalRun[] {
  return text
    .split("**")
    .map((piece, index): LegalRun => ({ text: piece, bold: index % 2 === 1 }))
    .filter((run) => run.text.length > 0);
}
