import { CalendarClock } from "lucide-react";
import { createElement, type AnchorHTMLAttributes } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { element } from "@/lib/test-helpers";

vi.mock("next/link", () => ({
  default: (props: AnchorHTMLAttributes<HTMLAnchorElement>) => createElement("a", props),
}));

import { Badge, BADGE_TONE, type BadgeTone } from "./badge";
import { Button, BUTTON_BOX, buttonClass } from "./button";
import { EmptyState } from "./empty-state";
import { ErrorState } from "./error-state";
import { Input, Label, Select, Textarea } from "./field";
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
import { Switch } from "./switch";
import { ListFact, ListTabs, TAB, TAB_REACH } from "./work-list";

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

  it("with wrap, lets a long title and a long line run on instead of cutting them", () => {
    const markup = html(
      createElement(ListRow, {
        title: "N".repeat(80),
        meta: "x".repeat(120),
        href: "/admin/requests/1",
        wrap: true,
      }),
    );
    expect(markup).not.toContain("truncate");
    expect(markup.match(/class="break-words /g)).toHaveLength(2);
    // Still one link over the whole row.
    expect(markup).toMatch(/<a href="\/admin\/requests\/1" class="[^"]*\bafter:inset-0\b/);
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

  // From 1440 px the text grows with the page (theme/panel.css, "Wide screens"); a px in a line
  // would not, and the line would stop matching its text.
  it("is sized in spacing steps alone, so a line grows with its text on a wide screen", () => {
    for (const size of ["xs", "sm", "base", "lg", "xl", "2xl", "3xl"] as const) {
      const classes = classesOf(html(createElement(SkeletonLine, { size })));
      expect(
        classes.filter((name) => /\[[^\]]*px\]/.test(name)),
        size,
      ).toEqual([]);
    }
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
      classesOf(html(element(SkeletonControl, { className: "h-9 rounded-pill" }, "Open"))),
    ).not.toContain("rounded-xs");
  });

  it("words hold their place: they are in it, unseen, under a bar", () => {
    const markup = html(element(SkeletonWords, { className: "text-sm font-bold" }, "Reason"));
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
      element(SkeletonControl, { className: "inline-flex h-9 px-4" }, "Due today"),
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

describe("Badge", () => {
  const TONES: BadgeTone[] = ["neutral", "info", "success", "warning", "danger", "urgent"];

  it("is a pill of caption type around its words, quiet unless told otherwise", () => {
    const markup = html(createElement(Badge, null, "Cancelled"));
    expect(markup).toMatch(/^<span class="[^"]*">Cancelled<\/span>$/);
    expect(classesOf(markup)).toEqual(
      expect.arrayContaining(["rounded-pill", "text-xs", "font-semibold", "min-h-6"]),
    );
    expect(classesOf(markup)).toEqual(expect.arrayContaining(BADGE_TONE.neutral.split(" ")));
  });

  it.each(TONES)("has a %s tone", (tone) => {
    const classes = classesOf(html(createElement(Badge, { tone }, "x")));
    expect(classes).toEqual(expect.arrayContaining(BADGE_TONE[tone].split(" ")));
  });

  it("keeps ink on every tint and on amber: only the red fill takes white", () => {
    for (const tone of ["success", "warning", "urgent", "neutral"] as const) {
      expect(BADGE_TONE[tone].split(" ")).toContain("text-panel-ink");
    }
    expect(BADGE_TONE.danger.split(" ")).toEqual(["bg-panel-danger", "text-panel-raised"]);
    expect(BADGE_TONE.info.split(" ")).toEqual(["bg-panel-info-soft", "text-panel-info"]);
  });
});

describe("Button", () => {
  it("is a secondary button unless told it is the screen's one action", () => {
    const secondary = classesOf(html(createElement(Button, { type: "button" }, "Clear")));
    expect(secondary).toEqual(expect.arrayContaining(["bg-panel-raised", "border-panel-control"]));
    const primary = classesOf(html(createElement(Button, { variant: "primary" }, "Apply")));
    // Ink on lime, never white on lime (docs/design/panel.md, "Pairs we do not use").
    expect(primary).toEqual(expect.arrayContaining(["bg-panel-brand", "text-panel-ink"]));
    expect(primary).not.toContain("text-panel-raised");
  });

  it("is 48 px tall on a phone and 40 px from 1024 px, with a control's radius", () => {
    for (const variant of ["primary", "secondary"] as const) {
      const classes = buttonClass({ variant }).split(" ");
      expect(classes).toEqual(expect.arrayContaining(["min-h-12", "lg:min-h-10", "rounded-sm"]));
      expect(classes).toEqual(expect.arrayContaining(BUTTON_BOX.split(" ")));
      expect(classes).toContain("focus-visible:outline-panel-brand-ink");
    }
  });

  it("gives a link the same box, and passes a button its own attributes", () => {
    expect(buttonClass().split(" ")).toEqual(expect.arrayContaining(BUTTON_BOX.split(" ")));
    const markup = html(
      createElement(Button, { type: "submit", "aria-disabled": true, className: "w-full" }, "Go"),
    );
    expect(markup).toMatch(
      /^<button class="[^"]*\bw-full\b[^"]*" type="submit" aria-disabled="true">/,
    );
  });
});

describe("the fields", () => {
  it("share one box: a control's edge and radius, 48 px on a phone, 40 px from 1024 px", () => {
    const input = classesOf(html(createElement(Input, { name: "zip" })));
    const select = classesOf(html(createElement(Select, { name: "status" })));
    for (const classes of [input, select]) {
      expect(classes).toEqual(
        expect.arrayContaining(["h-12", "lg:h-10", "rounded-sm", "border-panel-control"]),
      );
    }
  });

  it("are set at 16 px under 1024 px, so a phone does not zoom in on focus", () => {
    for (const markup of [
      html(createElement(Input, { name: "x" })),
      html(createElement(Select, { name: "x" })),
      html(createElement(Textarea, { name: "x" })),
    ]) {
      const classes = classesOf(markup);
      expect(classes).toEqual(expect.arrayContaining(["text-base", "lg:text-sm"]));
      expect(classes).toContain("focus-visible:ring-panel-brand-ink");
    }
  });

  it("keep their own attributes, in order, and a text area grows with its rows", () => {
    expect(html(createElement(Input, { name: "zip", defaultValue: "33301" }))).toMatch(
      /^<input class="[^"]*" name="zip" value="33301"\/>$/,
    );
    const area = html(createElement(Textarea, { name: "body", rows: 4 }));
    expect(classesOf(area)).not.toContain("h-12");
    expect(area).toContain('rows="4"');
    expect(html(createElement(Label, { htmlFor: "zip" }, "ZIP"))).toMatch(
      /^<label class="[^"]*\btext-panel-ink\b[^"]*" for="zip">ZIP<\/label>$/,
    );
  });
});

describe("ErrorState", () => {
  it("says what could not be read as an alert, with one way on", () => {
    const markup = html(
      createElement(ErrorState, {
        title: "We couldn't load the queue.",
        action: createElement("a", { href: "/admin/queue" }, "Try again"),
      }),
    );
    expect(markup).toMatch(/^<div role="alert"/);
    expect(markup).toContain("We couldn&#x27;t load the queue.</p>");
    expect(markup).toContain('<a href="/admin/queue">Try again</a>');
  });

  it("is calm: the icon carries the state, the words stay ink, the box is an empty state's", () => {
    const markup = html(createElement(ErrorState, { title: "x" }));
    const icon = /<svg[^>]*>/.exec(markup)?.[0] ?? "";
    expect(icon).toContain('aria-hidden="true"');
    expect(icon).toMatch(/class="[^"]*\btext-panel-danger\b/);
    expect(markup).toMatch(/<p class="[^"]*\btext-panel-ink\b[^"]*">x<\/p>/);
    expect(classesOf(markup)).toEqual(classesOf(html(createElement(EmptyState, { title: "x" }))));
    expect(markup).not.toContain("<a ");
  });
});

describe("ListTabs", () => {
  const tabs = [
    { key: "pending", href: "/admin/pros", label: "Pending", count: 7 },
    { key: "approved", href: "/admin/pros?status=approved", label: "Approved", count: 0 },
    { key: "rejected", href: "/admin/pros?status=rejected", label: "Rejected" },
  ];

  it("is a named navigation of links, the open one marked for a screen reader and filled with ink", () => {
    const markup = html(
      createElement(ListTabs, { label: "Status", tabs, current: "approved", locale: "en" }),
    );
    expect(markup).toMatch(/^<nav data-part="tabs" aria-label="Status"/);
    const links = markup.match(/<a [^>]*>/g) ?? [];
    expect(links).toHaveLength(3);
    expect(links.filter((link) => link.includes('aria-current="true"'))).toEqual([
      expect.stringContaining('href="/admin/pros?status=approved"'),
    ]);
    expect(classesOf(links[1] ?? "")).toEqual(
      expect.arrayContaining(["bg-panel-ink", "text-panel-raised", "border-panel-ink"]),
    );
    expect(classesOf(links[0] ?? "")).toEqual(
      expect.arrayContaining(["bg-panel-raised", "border-panel-line", "hover:bg-panel-sunken"]),
    );
  });

  it("is a 40 px chip reaching 48 px under 1024 px, with a focus ring nothing cancels", () => {
    const markup = html(
      createElement(ListTabs, { label: "Status", tabs, current: "pending", locale: "en" }),
    );
    for (const link of markup.match(/<a [^>]*>/g) ?? []) {
      const classes = classesOf(link);
      expect(classes).toEqual(expect.arrayContaining([...TAB.split(" "), ...TAB_REACH.split(" ")]));
      expect(classes).toEqual(
        expect.arrayContaining([
          "focus-visible:outline-2",
          "focus-visible:outline-panel-brand-ink",
        ]),
      );
      expect(classes).not.toContain("outline-none");
    }
  });

  it("says a count in tabular numerals, zero included, and none it does not know", () => {
    const markup = html(
      createElement(ListTabs, { label: "Status", tabs, current: "pending", locale: "en" }),
    );
    expect(markup).toMatch(/Pending<span class="tabular-nums [^"]*">7<\/span>/);
    expect(markup).toMatch(/Approved<span class="tabular-nums [^"]*">0<\/span>/);
    expect(markup).toMatch(/>Rejected<\/a>/);
  });
});

describe("ListFact", () => {
  it("names its fact beside it on a phone and for a screen reader only from 1024 px", () => {
    const markup = html(element(ListFact, { label: "ZIPs" }, "12"));
    expect(markup).toBe(
      '<div class="flex max-w-full min-w-0 items-baseline gap-1.5 text-sm lg:block"><span class="shrink-0 text-xs text-panel-muted lg:sr-only">ZIPs</span>12</div>',
    );
  });
});

describe("Switch", () => {
  it.each([
    [true, "On"],
    [false, "Off"],
  ])("is on or off (%s) in words too, never by color alone", (checked, state) => {
    const markup = html(
      createElement(Switch, { checked, label: "Approve pros", state, "aria-describedby": "why" }),
    );
    expect(markup).toMatch(
      new RegExp(`<button type="button" role="switch" aria-checked="${checked}"`),
    );
    expect(markup).toContain('aria-describedby="why"');
    expect(
      markup
        .replace(/<[^>]+>/g, "|")
        .split("|")
        .filter(Boolean),
    ).toEqual(["Approve pros", state]);
    // 48 px tall where the pointer may be a finger.
    expect(classesOf(markup)).toEqual(expect.arrayContaining(["min-h-12", "lg:min-h-10"]));
  });
});
