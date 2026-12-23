/*
 * The board's words in the browser (#778). The panel translates on the server (i18next,
 * `getT`); the open board draws itself again in the browser, where there is no catalog. The
 * page gives it the sentences it uses (messages.ts), and this picks and fills them the way
 * i18next does: the plural form by the count, `{{name}}` filled in as plain text. No React;
 * words.test.ts holds the two translators to the same sentences.
 */

import type catalog from "@/i18n/locales/en.json";

/** The sentences by their catalog key, a plural form under its own key ("…summary_one"). */
export type Words = Readonly<Record<string, string>>;

type Values = Readonly<Record<string, string | number>>;
type Keys<Branch, Path extends string> = Branch extends string
  ? Path
  : { [Name in keyof Branch & string]: Keys<Branch[Name], `${Path}.${Name}`> }[keyof Branch &
      string];
type Asked<Key> = Key extends `${infer Sentence}_${"zero" | "one" | "other" | "many"}`
  ? Sentence
  : Key;
type Admin = (typeof catalog)["admin"];

/**
 * A sentence the board may ask for, as the catalog spells it and without its plural form: a
 * key that is not in the catalog does not compile. (Only the catalog's type is read here:
 * none of its text comes into the browser this way.)
 */
export type WordKey = Asked<
  | Keys<Admin["home"], "admin.home">
  | Keys<Admin["pros"]["documentType"], "admin.pros.documentType">
  | Keys<Admin["support"]["topic"], "admin.support.topic">
>;

/** A catalog sentence, filled in: the part of i18next's `t` the board uses. */
export type T = (key: WordKey, values?: Values) => string;

export function translator(words: Words, locale: string): (key: string, values?: Values) => string {
  const plural = new Intl.PluralRules(locale);
  return (key, values = {}) => {
    const { count } = values;
    // With a count: the sentence for none if there is one, then the language's plural form.
    const forms =
      typeof count === "number"
        ? [...(count === 0 ? [`${key}_zero`] : []), `${key}_${plural.select(count)}`, key]
        : [key];
    const sentence = forms.map((form) => words[form]).find((found) => found !== undefined);
    // A key the page did not give is shown as it is, and so is a `{{name}}` with no value, as
    // i18next does: never an error.
    return (sentence ?? key).replace(/\{\{(\w+)\}\}/g, (blank, name: string) =>
      values[name] === undefined ? blank : String(values[name]),
    );
  };
}
