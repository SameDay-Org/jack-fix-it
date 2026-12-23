import type { Locale } from "@/i18n/config";
import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";

import type { Words } from "./words";

const CATALOG: Record<Locale, unknown> = { en, es };

/** The catalog's branches the open board speaks from: its own, and the two that name a row. */
const BRANCHES = ["admin.home", "admin.pros.documentType", "admin.support.topic"];

const isBranch = (node: unknown): node is Record<string, unknown> =>
  typeof node === "object" && node !== null && !Array.isArray(node);

function collect(node: unknown, key: string, into: Record<string, string>): void {
  if (typeof node === "string") into[key] = node;
  else if (isBranch(node)) {
    for (const [name, value] of Object.entries(node)) collect(value, `${key}.${name}`, into);
  }
}

/**
 * The board's sentences in one language, by catalog key: what the page gives the browser so
 * the open board can word itself there (words.ts). Only these branches leave the server, never
 * the catalog. A server file: it holds both catalogs.
 */
export function boardWords(locale: Locale): Words {
  const words: Record<string, string> = {};
  for (const path of BRANCHES) {
    const branch = path
      .split(".")
      .reduce<unknown>((node, name) => (isBranch(node) ? node[name] : undefined), CATALOG[locale]);
    collect(branch, path, words);
  }
  return words;
}
