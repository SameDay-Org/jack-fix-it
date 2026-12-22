import { createElement, type AnchorHTMLAttributes } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { element } from "@/lib/test-helpers";

vi.mock("next/link", () => ({
  default: (props: AnchorHTMLAttributes<HTMLAnchorElement>) => createElement("a", props),
}));

import { BackLink, KeyFact, Nothing, PAGE, PAGE_WIDTH, Section } from "./detail";
import { PageHeader } from "./page-header";

// The kit's frame of a record's page (detail.tsx), and the page heading it hands the focus to.
const html = renderToStaticMarkup;
const classesOf = (markup: string): string[] =>
  /class="([^"]*)"/.exec(markup)?.[1].split(" ") ?? [];

describe("the panel's page width (PAGE_WIDTH)", () => {
  it("is centred, as wide as the area beside the sidebar up to 1680 px, its margins growing", () => {
    // 420 spacing steps: 1680 px, and bigger with the page on a wide screen.
    expect(PAGE_WIDTH.split(" ")).toEqual(
      expect.arrayContaining(["mx-auto", "w-full", "max-w-420"]),
    );
    // 16 px on a phone and 32 px from 768 px, as the panel's margins always were; then wider from
    // 1440 px and 1920 px, the steps where the page itself grows (theme/panel.css).
    expect(PAGE_WIDTH.split(" ")).toEqual(
      expect.arrayContaining(["px-4", "md:px-8", "min-[90rem]:px-12", "min-[120rem]:px-16"]),
    );
  });

  it("leaves a record's page uncapped: the width is the layout's", () => {
    expect(PAGE.split(" ").filter((name) => name.startsWith("max-w-"))).toEqual([]);
  });
});

describe("a record's page (detail)", () => {
  it("draws a part as a section named by its own heading, with its one sentence", () => {
    const markup = html(
      element(
        Section,
        { id: "docs-title", title: "Documents", description: "Opened in a new tab." },
        "body",
      ),
    );

    expect(markup).toMatch(/^<section aria-labelledby="docs-title" class="flex flex-col gap-3">/);
    expect(markup).toContain(
      '<h2 id="docs-title" class="text-base font-semibold text-panel-ink">Documents</h2>',
    );
    expect(markup).toContain('<p class="text-sm text-panel-muted">Opened in a new tab.</p>');
    expect(markup).toMatch(/<\/div>body<\/section>$/);
    expect(html(element(Section, { id: "x", title: "Notes" }, "body"))).not.toContain("<p");
  });

  it("goes back to the list it is given, 48 px tall to a finger, with a focus ring that shows", () => {
    const markup = html(createElement(BackLink, { href: "/admin/pros", label: "All pros" }));

    expect(markup).toMatch(/^<a href="\/admin\/pros" class="/);
    expect(markup).toMatch(/<svg[^>]*aria-hidden="true"/);
    expect(markup).toMatch(/<\/svg>All pros<\/a>$/);
    const classes = classesOf(markup);
    // 20 px of text and 14 px above and below: 48 px to tap, under 1024 px.
    expect(classes).toEqual(
      expect.arrayContaining([
        "relative",
        "after:absolute",
        "after:-inset-y-3.5",
        "lg:after:hidden",
      ]),
    );
    expect(classes).toContain("focus-visible:outline-2");
    expect(classes).not.toContain("outline-none");
  });

  it("names a key fact over its value, in the facts' list", () => {
    expect(html(element(KeyFact, { term: "Payouts" }, "Set up"))).toBe(
      '<div class="flex min-w-0 flex-col gap-1"><dt class="text-xs text-panel-muted">Payouts</dt><dd class="text-sm text-panel-ink">Set up</dd></div>',
    );
  });

  it("gives the page's heading an id that takes the focus after an action, and shows its ring", () => {
    const markup = html(createElement(PageHeader, { title: "Sam Lee", titleId: "pro-name" }));
    const plain = html(createElement(PageHeader, { title: "Pros" }));

    expect(markup).toMatch(
      /<h1 id="pro-name" tabindex="-1" class="[^"]*focus-visible:outline-2[^"]*">Sam Lee<\/h1>/,
    );
    expect(markup).not.toContain("outline-none");
    expect(plain).toMatch(/<h1 class="/);
    expect(plain).not.toContain("tabindex");
  });

  it("says an empty part in one muted sentence, with no box", () => {
    expect(html(element(Nothing, {}, "No notes yet."))).toBe(
      '<p class="text-sm text-panel-muted">No notes yet.</p>',
    );
  });
});
