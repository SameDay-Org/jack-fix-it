/**
 * The Markdown of the legal texts (#638), parsed into blocks the page renders as React elements
 * (never as raw HTML). Only what the texts use is read: `#` and `##` headings, paragraphs, `- `
 * lists, `---` rules and `**bold**`. Anything else throws, so a new text that needs more fails its
 * test instead of showing stray Markdown on the page.
 */

/** A run of text, bold or not. */
export type Inline = { text: string; strong: boolean };

export type Block =
  | { kind: "heading"; level: 1 | 2; text: string }
  | { kind: "paragraph"; content: Inline[] }
  | { kind: "list"; items: Inline[][] }
  | { kind: "rule" };

/** Markdown this parser does not read: deeper headings, other lists, quotes, tables, HTML, code. */
const UNSUPPORTED_LINE = /^(#{3,}|\s*[*+] |\s*\d+[.)] |\s+- |>|\||<|```)/;
/** Inline Markdown it does not read: links, images, code, italics or a lone marker. */
const UNSUPPORTED_INLINE = /\[[^\]]*\]\(|`|\*|_\S[^_]*_|<[a-z/!]/i;

/** One line's text, split on `**`: the odd runs are bold. An unpaired `**` throws. */
export function parseInline(line: string): Inline[] {
  const parts = line.split("**");
  if (parts.length % 2 === 0) throw new Error(`Unpaired ** in: ${line}`);
  return parts.flatMap((text, index) => {
    if (UNSUPPORTED_INLINE.test(text)) throw new Error(`Unsupported Markdown in: ${line}`);
    return text ? [{ text, strong: index % 2 === 1 }] : [];
  });
}

export function parseMarkdown(source: string): Block[] {
  const blocks: Block[] = [];
  let paragraph: string[] = [];
  let list: Inline[][] = [];

  const flush = () => {
    if (paragraph.length) {
      blocks.push({ kind: "paragraph", content: parseInline(paragraph.join(" ")) });
      paragraph = [];
    }
    if (list.length) {
      blocks.push({ kind: "list", items: list });
      list = [];
    }
  };

  for (const raw of source.replace(/\r\n/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    if (!line) {
      flush();
    } else if (line.startsWith("# ") || line.startsWith("## ")) {
      flush();
      const level = line.startsWith("# ") ? 1 : 2;
      const [content] = parseInline(line.slice(level + 1));
      if (!content || content.strong) throw new Error(`Unsupported heading: ${line}`);
      blocks.push({ kind: "heading", level, text: content.text });
    } else if (line === "---") {
      flush();
      blocks.push({ kind: "rule" });
    } else if (UNSUPPORTED_LINE.test(line)) {
      throw new Error(`Unsupported Markdown: ${line}`);
    } else if (line.startsWith("- ")) {
      if (paragraph.length) flush();
      list.push(parseInline(line.slice(2)));
    } else {
      if (list.length) throw new Error(`A list item runs on to a second line: ${line}`);
      paragraph.push(line.trim());
    }
  }
  flush();
  return blocks;
}
