import { readFileSync } from "node:fs";

import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { FakeCookieJar, routeFetch } from "@/lib/test-helpers";

const { jar } = vi.hoisted(() => ({ jar: { current: null as unknown } }));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/navigation", () => ({
  redirect: (url: string) => {
    throw new Error(`redirect to ${url}`);
  },
}));

import { classesAt, layout } from "../loading-test-helpers";
import { decoded, me, signIn } from "../support/support-test-helpers";
import ProsLoading from "./loading";
import ProsPage from "./page";
import type { ProItem } from "./pros";
import { item, OTHER_PRO_ID, page as pageOf, PRO_ID } from "./pros-test-helpers";

const fetchMock = vi.fn<typeof fetch>();
const NAME = `${"María Guadalupe ".repeat(5)}`.trim(); // 79 characters

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

function api(items: ProItem[] | null, locale = "en", next: string | null = null): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me("agent", locale),
      "/v1/admin/pros": () =>
        items === null
          ? Response.json({ error: { code: "x" } }, { status: 500 })
          : Response.json(pageOf(items, { next_cursor: next })),
    }),
  );
}

async function page(query: Record<string, string> = {}): Promise<string> {
  return decoded(renderToStaticMarkup(await ProsPage({ searchParams: Promise.resolve(query) })));
}

async function loading(): Promise<string> {
  return decoded(renderToStaticMarkup(await ProsLoading()));
}

const part = (name: string): RegExp => new RegExp(`<[a-z]+ [^>]*data-part="${name}"[^>]*>`);
const rowsOf = (html: string): string[] => html.match(/<li[\s\S]*?<\/li>/g) ?? [];
const words = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

const TWO = [
  item(),
  item({
    id: OTHER_PRO_ID,
    name: "Sam L.",
    verification_status: "approved",
    payouts_enabled: true,
    zip_count: 50,
    documents: { pending: 0, approved: 2, rejected: 1 },
    submitted_at: null,
  }),
];

describe("the pros list's rows (#781)", () => {
  it("are one list, each row one link that covers it: one Tab stop per pro", async () => {
    api(TWO);
    const rows = rowsOf(await page());

    expect(rows).toHaveLength(2);
    for (const [index, id] of [PRO_ID, OTHER_PRO_ID].entries()) {
      const row = rows[index] ?? "";
      const links = row.match(/<a [^>]*>/g) ?? [];
      expect(links).toHaveLength(1);
      expect(links[0]).toContain(`href="/admin/pros/${id}"`);
      // The link's own box is the whole row (`ListRow`), and it shows where the focus is.
      expect(classesAt(row, /<a [^>]*>/)).toEqual(
        expect.arrayContaining([
          "after:absolute",
          "after:inset-0",
          "focus-visible:after:outline-2",
        ]),
      );
      expect(classesAt(row, /^<li[^>]*>/)).toContain("relative");
      expect(row).not.toMatch(/<(button|input|select|textarea)\b/);
      expect(row).not.toContain("tabindex");
    }
  });

  it("say their facts in one order: who, what they do, their documents, ZIPs, since when", async () => {
    api(TWO);
    const row = words(rowsOf(await page())[0] ?? "");

    const order = [
      "Lucía R.",
      en.admin.pros.noPayouts,
      "Categories: Plumbing",
      "Documents: Pending: 2",
      "Approved: 1",
      "ZIPs 3",
      "Waiting since",
    ].map((fact) => row.indexOf(fact));
    expect(order).not.toContain(-1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });

  it("keep a pro's payouts badge inside the name's line, so the row is not taller than its frame", async () => {
    api(TWO);
    const row = rowsOf(await page())[0] ?? "";

    // 24 px of badge in a 20 px line: set on the line's top, less 2 px above and below.
    const badge = new RegExp(`<span class="([^"]*)">${en.admin.pros.noPayouts}</span>`).exec(row);
    expect(badge?.[1]?.split(" ")).toEqual(
      expect.arrayContaining(["min-h-6", "-my-0.5", "align-top"]),
    );
  });

  it("names the columns once for the eye from 1024 px, and each fact in its row under that", async () => {
    api(TWO);
    const html = await page();

    const head = /<div aria-hidden="true" data-part="head"[^>]*>[\s\S]*?<\/div>\s*<\/div>/.exec(
      html,
    )?.[0];
    expect(words(head ?? "").trim()).toBe("Pro · Categories Documents ZIPs Waiting since");
    expect(classesAt(html, part("head"))).toEqual(expect.arrayContaining(["hidden", "lg:flex"]));
    const labels = [...(rowsOf(html)[0] ?? "").matchAll(/<span class="([^"]*)">([^<]*)<\/span>/g)]
      .filter(([, classes]) => classes?.split(" ").includes("lg:sr-only"))
      .map(([, , label]) => label);
    expect(labels).toEqual(["ZIPs", "Waiting since"]);
  });

  it("become cards on a phone and rows of one table from 1024 px", async () => {
    api(TWO);
    const html = await page();

    expect(classesAt(html, /<li[^>]*>/)).toEqual(
      expect.arrayContaining([
        "max-lg:flex-col",
        "max-lg:rounded-md",
        "max-lg:border",
        "max-lg:bg-panel-raised",
        "border-b",
        "min-h-16",
      ]),
    );
    expect(classesAt(html, /<ul[^>]*>/)).toEqual(
      expect.arrayContaining([
        "gap-2",
        "lg:gap-0",
        "[&_a]:scroll-mt-[calc(var(--work-bar,--spacing(21))+--spacing(9))]",
      ]),
    );
    expect(classesAt(html, part("list"))).toEqual(
      expect.arrayContaining(["lg:rounded-md", "lg:border", "lg:bg-panel-raised"]),
    );
    expect(classesAt(html, part("facts"))).toEqual(
      expect.arrayContaining(["flex", "flex-wrap", "lg:grid"]),
    );
  });

  it("wrap an 80-character name instead of cutting it or widening the page", async () => {
    api([item({ name: NAME })]);
    const row = rowsOf(await page())[0] ?? "";

    expect(row).toContain(NAME);
    expect(row).not.toContain("truncate");
    expect(classesAt(row, /<a [^>]*>/)).toContain("break-words");
  });

  it("say each document count as a badge in its status's tone, and figures in tabular numerals", async () => {
    api(TWO);
    const [first, second] = rowsOf(await page());

    expect(first).toMatch(/<span class="[^"]*\bbg-panel-warning\b[^"]*">Pending: 2<\/span>/);
    expect(first).toMatch(/<span class="[^"]*\bbg-panel-success-soft\b[^"]*">Approved: 1<\/span>/);
    expect(second).toMatch(/<span class="[^"]*\bborder-panel-line\b[^"]*">Rejected: 1<\/span>/);
    expect(first).toMatch(/<span class="[^"]*\btabular-nums\b[^"]*">Pending: 2<\/span>/);
    expect(first).toMatch(/<span class="[^"]*\btabular-nums\b[^"]*">3<\/span>/);
    // A tab's count.
    expect(await page()).toMatch(/Pending<span class="tabular-nums [^"]*">7<\/span>/);
  });
});

describe("the pros list's toolbar (#781)", () => {
  it("holds the status tabs and stays under the top bar while the list scrolls", async () => {
    api(TWO);
    const html = await page({ status: "approved" });

    expect(classesAt(html, part("bar"))).toEqual(
      expect.arrayContaining(["sticky", "top-[3.5rem]", "z-10", "bg-panel-canvas"]),
    );
    const bar = html.slice(html.search(part("bar")), html.search(part("list")));
    const tabs = bar.match(/<a [^>]*>/g) ?? [];
    expect(tabs).toHaveLength(3);
    expect(tabs.filter((tab) => tab.includes('aria-current="true"'))).toEqual([
      expect.stringContaining('href="/admin/pros?status=approved"'),
    ]);
    // The tab's focus ring is its own outline (no `outline-none` to cancel it).
    for (const tab of tabs) {
      expect(tab).toContain("focus-visible:outline-2");
      expect(tab).not.toContain("outline-none");
    }
  });
});

describe("the pros list's states (#781)", () => {
  it("says an empty status in one sentence, with no alert and no table", async () => {
    api([]);
    const html = await page();

    expect(html).toMatch(
      new RegExp(`<p class="[^"]*\\bfont-semibold\\b[^"]*">${en.admin.pros.empty.pending}</p>`),
    );
    expect(html).not.toContain('role="alert"');
    expect(html).not.toMatch(/data-part="(list|head|paging)"/);
    expect(html).toMatch(part("tabs"));
  });

  it("offers the way back to the newest past the last page", async () => {
    api([]);
    const html = await page({ status: "approved", cursor: "abc" });

    expect(html).toContain(en.admin.pros.noOlder);
    expect(html).toMatch(
      new RegExp(`href="/admin/pros\\?status=approved"[^>]*>${en.admin.pros.newest}<`),
    );
  });

  it("says a failed load calmly, as an alert with a retry, and keeps the tabs", async () => {
    api(null);
    const html = await page({ status: "approved" });

    const alert = /<div role="alert"[\s\S]*?<\/a>/.exec(html)?.[0] ?? "";
    expect(alert).toMatch(/<svg[^>]*class="[^"]*\btext-panel-danger\b/);
    expect(alert).toContain(en.admin.pros.loadError);
    expect(alert).toMatch(
      new RegExp(`href="/admin/pros\\?status=approved"[^>]*>${en.admin.pros.retry}`),
    );
    expect(html).toMatch(part("tabs"));
    expect(html).not.toMatch(part("list"));
    // Without an answer, no count: a tab never says a number it does not know.
    expect(html).not.toMatch(/data-part="tabs"[\s\S]*tabular-nums[\s\S]*role="alert"/);
  });

  it("pages with two plain links under the list", async () => {
    api(TWO, "en", "next");
    const html = await page({ status: "approved", cursor: "abc" });

    const paging = html.slice(html.search(part("paging")));
    expect(paging.match(/<a /g)).toHaveLength(2);
    expect(paging).toMatch(
      new RegExp(`href="/admin/pros\\?status=approved"[^>]*>${en.admin.pros.newest}<`),
    );
    expect(paging).toMatch(
      new RegExp(`href="/admin/pros\\?status=approved&cursor=next"[^>]*>${en.admin.pros.older}<`),
    );
  });
});

describe("the pros list's loading view (#781)", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)("is the page's frame, in %s", async (locale, text) => {
    api(TWO, locale);
    const html = await loading();

    expect(html).toMatch(/^<div aria-busy="true"/);
    expect(html).toContain(`>${text.admin.pros.title}</h1>`);
    expect(html).toContain(text.admin.pros.subtitle);
    expect(html).toContain(`<p role="status" class="sr-only">${text.admin.pros.loading}</p>`);
    const tabs = html.slice(html.search(part("tabs")), html.search(part("list")));
    expect(tabs.match(/data-skeleton="control"/g)).toHaveLength(3);
    for (const status of ["pending", "approved", "rejected"] as const) {
      expect(tabs).toContain(`>${text.admin.pros.status[status]}<`);
    }
    const { pro, categories } = text.admin.pros.columns;
    expect(html).toContain(`>${pro} · ${categories}</span>`);
    for (const name of ["documents", "zips", "submitted"] as const) {
      expect(html).toContain(`>${text.admin.pros.columns[name]}</span>`);
    }
    expect(html).not.toMatch(/<(a|button|input|select)\b/);
    expect(html).not.toMatch(/animate-(pulse|spin|bounce)/);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/v1/admin/pros"))).toBe(
      false,
    );
  });

  it("has the page's boxes, one for one, so nothing moves when the pros arrive", async () => {
    api(TWO);
    const [frame, real] = [await loading(), await page()];

    expect(classesAt(frame, /^<div[^>]*>/)).toEqual(classesAt(real, /^<div[^>]*>/));
    for (const name of ["work", "bar", "tabs", "list", "facts"]) {
      expect(classesAt(frame, part(name)), name).toEqual(classesAt(real, part(name)));
    }
    expect(layout(classesAt(frame, part("head")))).toEqual(layout(classesAt(real, part("head"))));
    expect(classesAt(frame, /<ul[^>]*>/)).toEqual(classesAt(real, /<ul[^>]*>/));
    expect(layout(classesAt(frame, /<li[^>]*>/))).toEqual(layout(classesAt(real, /<li[^>]*>/)));
    // A tab's block is the tab's box (plus what makes a block a block).
    const tab = classesAt(real, /<a [^>]*href="\/admin\/pros\?status=approved"[^>]*>/);
    const block = classesAt(frame, /<span [^>]*data-skeleton="control"[^>]*>/);
    const own = ["max-w-full", "overflow-hidden"];
    expect(layout(block).filter((name) => !own.includes(name))).toEqual(layout(tab));
  });

  it("sets a caption as the page does: a small line of its own on a phone, in a body line from 1024 px", async () => {
    api(TWO);
    const [frame, real] = [await loading(), await page()];
    const caption = en.admin.pros.nothingPending;

    // The page: small words in a fact that is a row of boxes on a phone and a block from 1024 px,
    // where its line is the body's.
    const fact = new RegExp(
      `<div class="([^"]*)"><span[^>]*>[^<]*</span><span class="text-xs[^"]*">${caption}`,
    );
    expect(fact.exec(real)?.[1]?.split(" ")).toEqual(
      expect.arrayContaining(["flex", "text-sm", "lg:block"]),
    );
    // The frame: the same small words, in a box whose line follows.
    const words = new RegExp(
      `<span aria-hidden="true" data-skeleton="words" class="([^"]*)"><span class="invisible"><span class="text-xs">${caption}<`,
    );
    expect(words.exec(frame)?.[1]?.split(" ")).toEqual(
      expect.arrayContaining(["block", "text-xs", "lg:text-sm"]),
    );
  });
});

describe("the pros list's colors (#781)", () => {
  it("are panel roles, never a deck token", () => {
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration|shadow)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of ["page.tsx", "loading.tsx", "frame.ts", "status-badge.tsx"]) {
      const source = readFileSync(new URL(file, import.meta.url), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
      expect(source, file).not.toMatch(/@\/components\/ui\//);
      expect(source, file).not.toMatch(/\[#[0-9a-fA-F]{3,8}\]|rgba?\(|hsla?\(|oklch\(/);
    }
  });
});
