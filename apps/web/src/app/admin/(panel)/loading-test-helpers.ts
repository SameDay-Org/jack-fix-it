// What the tests of the loading views share: reading the boxes of a page and of its loading
// view out of their markup, to say they are laid out alike.

/** The classes of the first tag that matches; a tag that is not there fails the test. */
export function classesAt(html: string, tag: RegExp): string[] {
  const found = tag.exec(html)?.[0];
  if (found === undefined) throw new Error(`no tag matches ${String(tag)}`);
  return (/class="([^"]*)"/.exec(found)?.[1] ?? "").split(" ");
}

const PLACE =
  /^((sm|md|lg|xl):)?(flex|inline-flex|flex-col|flex-wrap|grid|grid-cols-\S+|hidden|block|h-full|items-\S+|justify-\S+|self-\S+|gap(-[xy])?-\S+|p[xy]?-\S+|max-w-\S+|overflow-hidden)$/;

/**
 * The classes that place a box and size it, in order, without its colors, radius or shadow:
 * what a loading view must share with its page. A `p-*` that `px-*` and `py-*` both override
 * (a deck card's own padding under a row's) is left out.
 */
export function layout(classes: string[]): string[] {
  const kept = classes.filter((name) => PLACE.test(name));
  const overridden =
    kept.some((name) => name.startsWith("px-")) && kept.some((name) => name.startsWith("py-"));
  return kept.filter((name) => !(overridden && name.startsWith("p-"))).sort();
}
