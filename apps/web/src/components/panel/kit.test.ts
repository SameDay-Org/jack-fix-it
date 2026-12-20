import { CalendarClock } from "lucide-react";
import { createElement, type AnchorHTMLAttributes } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("next/link", () => ({
  default: (props: AnchorHTMLAttributes<HTMLAnchorElement>) => createElement("a", props),
}));

import { EmptyState } from "./empty-state";
import { Kbd } from "./kbd";
import { ListRow, ROW_DENSITY } from "./list-row";
import { PageHeader } from "./page-header";
import {
  Skeleton,
  SkeletonCard,
  SkeletonControl,
  SkeletonLine,
  SkeletonRow,
  SkeletonStat,
  SkeletonTableRow,
  SkeletonWords,
} from "./skeleton";
import { Stat, type StatTone } from "./stat";

const html = renderToStaticMarkup;
const classesOf = (markup: string): string[] =>
  /class="([^"]*)"/.exec(markup)?.[1].split(" ") ?? [];

describe("PageHeader", () => {
  it("gives the page its one h1, the sentence under it and the actions", () => {
    const markup = html(
      createElement(PageHeader, {
        title: "Operations queue",
        description: "Requests by what they need next.",
        actions: createElement("button", null, "Export"),
      }),
    );
    expect(markup.match(/<h1/g)).toHaveLength(1);
    expect(markup).toMatch(/<h1[^>]*>Operations queue<\/h1>/);
    expect(markup).toMatch(/<p[^>]*>Requests by what they need next\.<\/p>/);
    expect(markup).toContain("<button>Export</button>");
  });

  it("renders no empty sentence and no empty actions", () => {
    const markup = html(createElement(PageHeader, { title: "Pros" }));
    expect(markup).not.toContain("<p");
    expect(markup.match(/<div/g)).toHaveLength(2);
  });

  it("breaks an 80-character title instead of widening the page", () => {
    expect(html(createElement(PageHeader, { title: "M".repeat(80) }))).toMatch(
      /<h1 class="[^"]*\bbreak-words\b/,
    );
  });
});

describe("Stat", () => {
  it("shows a count in tabular numerals, in the reader's digits", () => {
    const markup = html(createElement(Stat, { label: "Open", value: 1234, locale: "es" }));
    expect(markup).toContain(">Open</p>");
    expect(markup).toMatch(/<span class="tabular-nums[^"]*">1234<\/span>/);
    expect(html(createElement(Stat, { label: "Open", value: 1234, locale: "en" }))).toContain(
      ">1,234</span>",
    );
  });

  it("shows a formatted value as given, and no change when there is none", () => {
    const markup = html(
      createElement(Stat, { label: "Median", value: "4 h 12 min", locale: "en" }),
    );
    expect(markup).toContain(">4 h 12 min</p>");
    expect(markup).not.toContain("data-tone");
  });

  it.each<[StatTone, string]>([
    ["neutral", "text-panel-muted"],
    ["positive", "text-panel-brand-ink"],
    ["negative", "text-panel-danger"],
    ["warning", "bg-panel-warning"],
  ])("marks a %s change with an icon as well as a color", (tone, color) => {
    const markup = html(
      createElement(Stat, { label: "Late", value: 3, locale: "en", delta: "+2 this week", tone }),
    );
    const delta = new RegExp(`<p data-tone="${tone}" class="([^"]*)"><svg[^>]*aria-hidden="true"`);
    expect(delta.exec(markup)?.[1].split(" ")).toContain(color);
    expect(markup).toContain("+2 this week</p>");
  });

  it("never sets amber as text on a light surface: the warning is a fill with ink on it", () => {
    const markup = html(
      createElement(Stat, {
        label: "Late",
        value: 3,
        locale: "en",
        delta: "3 late",
        tone: "warning",
      }),
    );
    expect(markup).not.toContain("text-panel-warning");
    expect(markup).toMatch(/data-tone="warning" class="[^"]*\btext-panel-ink\b/);
  });
});

describe("ListRow", () => {
  it("is one list item whose title is the link that covers the whole row", () => {
    const markup = html(
      createElement(ListRow, {
        title: "JF-000124",
        meta: "Handyman · 33101",
        href: "/admin/requests/1",
        trailing: createElement("span", null, "New"),
      }),
    );
    expect(markup).toMatch(/^<li data-density="comfortable"/);
    expect(markup.match(/<a /g)).toHaveLength(1);
    expect(markup).toMatch(
      /<a href="\/admin\/requests\/1" class="[^"]*\bafter:inset-0\b[^"]*">JF-000124<\/a>/,
    );
    expect(markup).toContain("Handyman · 33101</p>");
    expect(markup).toContain("<span>New</span>");
  });

  it("is plain text without an address, and does not look clickable", () => {
    const markup = html(createElement(ListRow, { title: "Ana" }));
    expect(markup).not.toContain("<a ");
    expect(classesOf(markup)).not.toContain("hover:bg-panel-sunken");
  });

  it("cuts a long title with an ellipsis instead of widening the list", () => {
    const markup = html(createElement(ListRow, { title: "N".repeat(80), meta: "x".repeat(120) }));
    expect(markup.match(/class="truncate /g)).toHaveLength(2);
  });

  it.each(["comfortable", "compact"] as const)("has a %s density", (density) => {
    const markup = html(createElement(ListRow, { title: "Ana", density }));
    expect(classesOf(markup)).toEqual(expect.arrayContaining(ROW_DENSITY[density].split(" ")));
  });

  it("keeps a 48 px touch target on a phone when compact", () => {
    expect(ROW_DENSITY.compact.split(" ")).toEqual(
      expect.arrayContaining(["min-h-12", "lg:min-h-10"]),
    );
  });
});

describe("EmptyState", () => {
  it("says what is missing in a title and one sentence, with one action", () => {
    const markup = html(
      createElement(
        EmptyState,
        {
          title: "No follow-ups today",
          action: createElement("a", { href: "/admin/queue" }, "Open the queue"),
        },
        "Follow-ups you set on a request show up here on their day.",
      ),
    );
    expect(markup).toContain(">No follow-ups today</p>");
    expect(markup).toContain(">Follow-ups you set on a request show up here on their day.</p>");
    expect(markup).toContain('<a href="/admin/queue">Open the queue</a>');
  });

  it("has a plain decorative icon: hidden from a screen reader, with no colored circle", () => {
    const markup = html(createElement(EmptyState, { title: "Nothing here" }));
    const icon = /<svg[^>]*class="([^"]*)"[^>]*>/.exec(markup);
    expect(icon?.[0]).toContain('aria-hidden="true"');
    expect(icon?.[1]).not.toMatch(/\bbg-|rounded/);
    expect(markup).not.toContain("<a ");
  });

  it("takes another icon", () => {
    const standard = html(createElement(EmptyState, { title: "Nothing here" }));
    expect(
      html(createElement(EmptyState, { title: "Nothing here", icon: CalendarClock })),
    ).not.toBe(standard);
  });
});

describe("Skeleton", () => {
  it.each([
    ["line", createElement(SkeletonLine)],
    ["stat", createElement(SkeletonStat)],
    ["row", createElement(SkeletonRow)],
    ["table-row", createElement(SkeletonTableRow, { columns: 4 })],
    ["card", createElement(SkeletonCard)],
    ["words", createElement(SkeletonWords, null, "Reason")],
    ["control", createElement(SkeletonControl, null, "Open")],
  ])("the %s is hidden from a screen reader", (kind, element) => {
    const tag = /^<[a-z]+ [^>]*>/.exec(html(element))?.[0];
    expect(tag).toContain('aria-hidden="true"');
    expect(tag).toContain(`data-skeleton="${kind}"`);
  });

  it("is a still gray block whose sheen is the only thing that moves", () => {
    const classes = classesOf(html(createElement(Skeleton, { className: "h-9 w-20" })));
    expect(classes).toEqual(
      expect.arrayContaining(["bg-panel-skeleton", "after:animate-panel-sheen", "h-9", "w-20"]),
    );
    // The sheen rests outside the block: with no animation (Reduce Motion) it never shows.
    expect(classes).toEqual(expect.arrayContaining(["overflow-hidden", "after:-translate-x-full"]));
  });

  // Tailwind's spacing step is 4 px; the line heights are those of text-xs, -sm, -xl and -2xl.
  it.each([
    ["xs", 16],
    ["sm", 20],
    ["base", 24],
    ["lg", 28],
    ["xl", 28],
    ["2xl", 32],
    ["3xl", 36],
  ] as const)("a %s line takes its text line's height (%d px)", (size, lineHeight) => {
    const classes = classesOf(html(createElement(SkeletonLine, { size })));
    const px = (prefix: string): number => {
      const value = classes.find((name) => name.startsWith(`${prefix}-`))?.slice(prefix.length + 1);
      const literal = /^\[(\d+)px\]$/.exec(value ?? "");
      return literal ? Number(literal[1]) : Number(value) * 4;
    };
    expect(px("h") + 2 * px("my")).toBe(lineHeight);
  });

  it("has one radius: its own, or the one it is given", () => {
    const radii = (className?: string): string[] =>
      classesOf(html(createElement(Skeleton, { className }))).filter((name) =>
        name.startsWith("rounded-"),
      );
    expect(radii()).toEqual(["rounded-xs"]);
    expect(radii("h-9 w-20")).toEqual(["rounded-xs"]);
    // The site's pill is not a radius `cn` knows: with ours kept beside it, ours would win.
    expect(radii("h-9 w-20 rounded-pill")).toEqual(["rounded-pill"]);
    expect(radii("h-80 rounded-md")).toEqual(["rounded-md"]);
    expect(
      classesOf(
        html(createElement(SkeletonControl, { className: "h-9 rounded-pill", children: "Open" })),
      ),
    ).not.toContain("rounded-xs");
  });

  it("words hold their place: they are in it, unseen, under a bar", () => {
    const markup = html(
      createElement(SkeletonWords, { className: "text-sm font-bold", children: "Reason" }),
    );
    // As wide as the words, never wider than its row, in the words' own type.
    expect(classesOf(markup)).toEqual(
      expect.arrayContaining(["block", "w-fit", "max-w-full", "text-sm", "font-bold"]),
    );
    expect(markup).toContain('<span class="invisible">Reason</span>');
    // The words' box is not the gray block: the bar lies over them, a line's bar high.
    expect(classesOf(markup)).not.toContain("bg-panel-skeleton");
    const bar = /<span aria-hidden="true" class="([^"]*)"><\/span>/.exec(markup)?.[1].split(" ");
    expect(bar).toEqual(expect.arrayContaining(["absolute", "bg-panel-skeleton"]));
    expect(bar).not.toContain("relative");
  });

  it("a control holds its place: the whole box is the block, its label unseen in it", () => {
    const markup = html(
      createElement(SkeletonControl, { className: "inline-flex h-9 px-4", children: "Due today" }),
    );
    expect(classesOf(markup)).toEqual(
      expect.arrayContaining(["bg-panel-skeleton", "w-fit", "max-w-full", "inline-flex", "h-9"]),
    );
    expect(markup).toContain('<span class="invisible">Due today</span>');
  });

  it("the row has the list row's box at each density, so the list does not jump", () => {
    for (const density of ["comfortable", "compact"] as const) {
      const row = classesOf(html(createElement(ListRow, { title: "Ana", meta: "x", density })));
      const skeleton = classesOf(html(createElement(SkeletonRow, { density })));
      const box = (classes: string[]): string[] =>
        classes.filter((name) => /^(md:)?(min-h|py|px|gap|border)/.test(name)).sort();
      expect(box(skeleton)).toEqual(box(row));
    }
  });

  it("the stat has the stat's box", () => {
    const box = (markup: string): string[] =>
      classesOf(markup)
        .filter((name) => /^(p|gap|border|rounded)-/.test(name))
        .sort();
    expect(box(html(createElement(SkeletonStat)))).toEqual(
      box(html(createElement(Stat, { label: "Open", value: 1, locale: "en" }))),
    );
    expect(
      html(createElement(SkeletonStat, { delta: true })).match(/data-skeleton="line"/g),
    ).toHaveLength(3);
    expect(html(createElement(SkeletonStat)).match(/data-skeleton="line"/g)).toHaveLength(2);
  });

  it("the table row has one cell per column, tighter when compact", () => {
    const comfortable = html(createElement(SkeletonTableRow, { columns: 6 }));
    expect(comfortable.match(/<td/g)).toHaveLength(6);
    expect(comfortable).toContain("py-3.5");
    expect(html(createElement(SkeletonTableRow, { columns: 2, density: "compact" }))).toContain(
      "py-2",
    );
  });

  it("the card has a heading and the lines asked for", () => {
    expect(
      html(createElement(SkeletonCard, { lines: 4 })).match(/data-skeleton="line"/g),
    ).toHaveLength(5);
  });
});

describe("Kbd", () => {
  it("is a keycap, light or on the navy sidebar", () => {
    expect(html(createElement(Kbd, null, "g"))).toMatch(
      /^<kbd class="[^"]*\bbg-panel-raised\b[^"]*">g<\/kbd>$/,
    );
    expect(html(createElement(Kbd, { tone: "nav" }, "?"))).toMatch(/\bbg-panel-nav-raised\b/);
  });
});
