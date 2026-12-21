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
  useRouter: () => ({ refresh: () => {} }),
}));

import { classesAt, layout } from "../loading-test-helpers";
import { decoded, me, signIn } from "../support/support-test-helpers";
import QueueLoading from "./loading";
import QueuePage from "./page";
import { QUEUE_TABS } from "./queue";
import { AGENT_ID, item, NOW, OTHER_REQUEST_ID, REQUEST_ID, summary } from "./queue-test-helpers";

const fetchMock = vi.fn<typeof fetch>();
const NAME = `${"María Guadalupe ".repeat(5)}`.trim(); // 79 characters

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(NOW));
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

function api(items: unknown[] | null, locale = "en", next: string | null = null): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me("agent", locale),
      "/v1/admin/requests": () =>
        items === null
          ? Response.json({ error: { code: "x" } }, { status: 500 })
          : Response.json({ items, next_cursor: next }),
      "/v1/admin/requests/summary": () => Response.json(summary()),
      "/v1/categories": () => Response.json([]),
    }),
  );
}

async function page(query: Record<string, string> = {}): Promise<string> {
  return decoded(renderToStaticMarkup(await QueuePage({ searchParams: Promise.resolve(query) })));
}

async function loading(): Promise<string> {
  return decoded(renderToStaticMarkup(await QueueLoading()));
}

const part = (name: string): RegExp => new RegExp(`<[a-z]+ [^>]*data-part="${name}"[^>]*>`);
const rowsOf = (html: string): string[] => html.match(/<li[\s\S]*?<\/li>/g) ?? [];
const words = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

const TWO = [
  item(),
  item({
    id: OTHER_REQUEST_ID,
    public_code: "JF-000182",
    urgency: "high",
    assigned_agent: { id: AGENT_ID, name: "Eva" },
  }),
];

describe("the queue's rows (#780)", () => {
  it("are one list, each row one link that covers it: one Tab stop per request", async () => {
    api(TWO);
    const rows = rowsOf(await page());

    expect(rows).toHaveLength(2);
    for (const [index, id] of [REQUEST_ID, OTHER_REQUEST_ID].entries()) {
      const row = rows[index] ?? "";
      const links = row.match(/<a [^>]*>/g) ?? [];
      expect(links).toHaveLength(1);
      expect(links[0]).toContain(`href="/admin/requests/${id}"`);
      // The link's own box is the whole row (`ListRow`), and it shows where the focus is.
      expect(classesAt(row, /<a [^>]*>/)).toEqual(
        expect.arrayContaining([
          "after:absolute",
          "after:inset-0",
          "focus-visible:after:outline-2",
        ]),
      );
      expect(classesAt(row, /^<li[^>]*>/)).toContain("relative");
      // Nothing else in the row takes the focus, and nothing takes the row out of the order.
      expect(row).not.toMatch(/<(button|input|select|textarea)\b/);
      expect(row).not.toContain("tabindex");
    }
  });

  it("say their facts in one order: who and what, status, first contact, age, who holds it", async () => {
    api(TWO);
    const row = words(rowsOf(await page())[1] ?? "");

    const order = [
      "JF-000182",
      "Ana P.",
      "Urgent",
      "Category and ZIP: Plumbing · 33301",
      "Status: Received",
      "First contact",
      "left",
      "Age 2 min",
      "Held by Eva",
    ].map((fact) => row.indexOf(fact));
    expect(order).not.toContain(-1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });

  it("names the columns once for the eye from 1024 px, and each fact in its row under that", async () => {
    api(TWO);
    const html = await page();

    const head = /<div aria-hidden="true" data-part="head"[^>]*>[\s\S]*?<\/div>\s*<\/div>/.exec(
      html,
    )?.[0];
    expect(words(head ?? "").trim()).toBe("Request Status First contact Age Held by");
    expect(classesAt(html, part("head"))).toEqual(expect.arrayContaining(["hidden", "lg:flex"]));
    // In a row: written beside the fact on a phone, kept for a screen reader from 1024 px.
    const labels = [...(rowsOf(html)[0] ?? "").matchAll(/<span class="([^"]*)">([^<]*)<\/span>/g)]
      .filter(([, classes]) => classes?.split(" ").includes("lg:sr-only"))
      .map(([, , label]) => label);
    expect(labels).toEqual(["First contact", "Age", "Held by"]);
  });

  it("become cards on a phone and rows of one table from 1024 px", async () => {
    api(TWO);
    const html = await page();

    const row = classesAt(html, /<li[^>]*>/);
    expect(row).toEqual(
      expect.arrayContaining([
        "max-lg:flex-col",
        "max-lg:rounded-md",
        "max-lg:border",
        "max-lg:bg-panel-raised",
        "border-b",
        "min-h-16",
      ]),
    );
    expect(classesAt(html, /<ul[^>]*>/)).toEqual(expect.arrayContaining(["gap-2", "lg:gap-0"]));
    // A focused row is scrolled clear of the filters' bar at the height the bar says it has
    // now (its padding above the link too); the page's scroll padding clears the top bar.
    expect(classesAt(html, /<ul[^>]*>/)).toContain(
      "[&_a]:scroll-mt-[calc(var(--work-bar,--spacing(21))+--spacing(9))]",
    );
    expect(classesAt(html, part("list"))).toEqual(
      expect.arrayContaining(["lg:rounded-md", "lg:border", "lg:bg-panel-raised"]),
    );
    // The facts are a wrapping line on a phone and fixed columns from 1024 px.
    expect(classesAt(html, part("facts"))).toEqual(
      expect.arrayContaining(["flex", "flex-wrap", "lg:grid"]),
    );
  });

  it("wrap an 80-character name instead of cutting it or widening the page", async () => {
    api([item({ customer_name: NAME, assigned_agent: { id: AGENT_ID, name: NAME } })]);
    const row = rowsOf(await page())[0] ?? "";

    expect(row.split(NAME)).toHaveLength(3);
    expect(row).not.toContain("truncate");
    expect(classesAt(row, /<a [^>]*>/)).toContain("break-words");
    expect(row).toMatch(new RegExp(`<span class="[^"]*\\bbreak-words\\b[^"]*">${NAME}</span>`));
  });

  it("mark new rows through the list that watches them, and set figures in tabular numerals", async () => {
    api(TWO);
    const html = await page();

    expect(classesAt(html, /<ul[^>]*>/)).toContain("*:data-new:animate-panel-row");
    expect(html).toMatch(/<span class="tabular-nums">JF-000181<\/span>/);
    expect(html).toMatch(/<span class="[^"]*\btabular-nums\b[^"]*">2 min<\/span>/);
    expect(html).toMatch(/<span class="tabular-nums">33301<\/span>/);
    // A tab's count, and the timer.
    expect(html).toMatch(/New<span class="tabular-nums [^"]*">7<\/span>/);
    expect(classesAt(html, /<span data-tone="calm"[^>]*>/)).toContain("tabular-nums");
  });
});

describe("the queue's toolbar (#780)", () => {
  it("stays under the top bar while the list scrolls, with the server's own form in it", async () => {
    api(TWO);
    const html = await page({ tab: "urgent" });

    expect(classesAt(html, part("bar"))).toEqual(
      expect.arrayContaining(["sticky", "top-[3.5rem]", "z-10", "bg-panel-canvas"]),
    );
    const bar = html.slice(html.search(part("bar")), html.search(part("list")));
    const form = /<form[^>]*>/.exec(bar)?.[0] ?? "";
    for (const attribute of [
      'method="get"',
      'action="/admin/queue"',
      'aria-label="Filter the requests"',
    ]) {
      expect(form).toContain(attribute);
    }
    for (const field of ['name="q"', 'name="status"', 'name="category_id"', 'name="zip"']) {
      expect(bar).toContain(field);
    }
    expect(bar).toMatch(
      /<button class="[^"]*\bbg-panel-brand\b[^"]*" type="submit">Apply<\/button>/,
    );
  });

  it("is one button on a phone, closed until asked, that says how many filters are applied", async () => {
    api(TWO);
    const html = await page({ tab: "all", zip: "33301", status: "received" });

    const toggle = /<button type="button" aria-expanded="false" aria-controls="([^"]+)"[^>]*>/.exec(
      html,
    );
    expect(toggle).not.toBeNull();
    expect(classesAt(html, part("bar-phone"))).toContain("lg:hidden");
    expect(html).toMatch(/<\/svg>Filters<\/button><p class="[^"]*">Applied: 2<\/p>/);
    // The fields are out of sight under 1024 px only, and always there from 1024 px.
    expect(html).toContain(`<div id="${toggle?.[1]}" data-open="false" class="max-lg:hidden">`);
  });

  it("says nothing about applied filters when there are none", async () => {
    api(TWO);
    expect(await page()).not.toContain("Applied:");
  });
});

describe("the queue's states (#780)", () => {
  it("says an empty bucket in one sentence, set left, with no alert and no way out it does not need", async () => {
    api([]);
    const html = await page();

    expect(html).toMatch(/<p class="[^"]*\bfont-semibold\b[^"]*">No new requests\.<\/p>/);
    expect(html).not.toContain('role="alert"');
    expect(html).not.toMatch(/data-part="(list|head|paging)"/);
    expect(html).not.toContain("text-center");
  });

  it("offers to clear the filters when they match nothing, and the way back past the last page", async () => {
    api([]);
    const filtered = await page({ tab: "urgent", zip: "33301" });
    expect(filtered).toContain("No request matches these filters.");
    expect(filtered.match(/href="\/admin\/queue\?tab=urgent"[^>]*>Clear</g)).toHaveLength(2);

    const past = await page({ tab: "urgent", cursor: "abc" });
    expect(past).toContain("No more requests.");
    expect(past).toMatch(/href="\/admin\/queue\?tab=urgent"[^>]*>Back to the start</);
  });

  it("says a failed load calmly, as an alert with a retry, and keeps the tabs and the filters", async () => {
    api(null);
    const html = await page({ tab: "urgent" });

    const alert = /<div role="alert"[\s\S]*?<\/a>/.exec(html)?.[0] ?? "";
    expect(alert).toMatch(/<svg[^>]*class="[^"]*\btext-panel-danger\b/);
    expect(alert).toMatch(/<p class="[^"]*\btext-panel-ink\b[^"]*">We couldn't load the queue\./);
    expect(alert).toMatch(/href="\/admin\/queue\?tab=urgent"[^>]*>Try again/);
    expect(html).toMatch(part("tabs"));
    expect(html).toMatch(part("fields"));
    expect(html).not.toMatch(part("list"));
  });

  it("pages with two plain links under the list", async () => {
    api(TWO, "en", "next");
    const html = await page({ tab: "all", cursor: "abc" });

    const paging = html.slice(html.search(part("paging")));
    expect(paging.match(/<a /g)).toHaveLength(2);
    expect(paging).toMatch(/href="\/admin\/queue\?tab=all"[^>]*>Back to the start</);
    expect(paging).toMatch(/href="\/admin\/queue\?tab=all&cursor=next"[^>]*>More requests</);
  });
});

describe("the queue's loading view (#780)", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)("is the page's frame, in %s", async (locale, text) => {
    api(TWO, locale);
    const html = await loading();

    expect(html).toMatch(/^<div aria-busy="true"/);
    expect(html).toContain(`>${text.admin.queue.title}</h1>`);
    expect(html).toContain(text.admin.queue.subtitle);
    expect(html).toContain(`<p role="status" class="sr-only">${text.admin.queue.loading}</p>`);
    // Every tab's words hold its place, unseen; no tab is a link yet.
    const tabs = html.slice(html.search(part("tabs")), html.search(part("work")));
    expect(tabs.match(/data-skeleton="control"/g)).toHaveLength(QUEUE_TABS.length);
    for (const tab of QUEUE_TABS) expect(tabs).toContain(`>${text.admin.queue.tabs[tab]}<`);
    expect(html).not.toMatch(/<(a|button|input|select)\b/);
    // The filters' names and the columns' names, unseen too.
    for (const name of [
      "search",
      "status",
      "category",
      "zip",
      "assigned",
      "toggle",
      "apply",
    ] as const) {
      expect(html).toContain(text.admin.queue.filters[name]);
    }
    for (const name of ["request", "status", "firstContact", "age", "agent"] as const) {
      expect(html).toContain(`>${text.admin.queue.columns[name]}</span>`);
    }
  });

  it("has the page's boxes, one for one, so nothing moves when the requests arrive", async () => {
    api(TWO);
    const [frame, real] = [await loading(), await page()];

    expect(classesAt(frame, /^<div[^>]*>/)).toEqual(classesAt(real, /^<div[^>]*>/));
    for (const name of ["tabs", "work", "bar", "bar-phone", "fields", "list", "facts"]) {
      expect(classesAt(frame, part(name)), name).toEqual(classesAt(real, part(name)));
    }
    expect(layout(classesAt(frame, part("head")))).toEqual(layout(classesAt(real, part("head"))));
    expect(classesAt(frame, /<ul[^>]*>/)).toEqual(
      classesAt(real, /<ul[^>]*>/).filter((name) => name !== "*:data-new:animate-panel-row"),
    );
    expect(layout(classesAt(frame, /<li[^>]*>/))).toEqual(layout(classesAt(real, /<li[^>]*>/)));
    // A tab's block is the tab's box (plus what makes a block a block).
    const tab = classesAt(real, /<a [^>]*href="\/admin\/queue\?tab=urgent"[^>]*>/);
    const block = classesAt(frame, /<span [^>]*data-skeleton="control"[^>]*>/);
    const own = ["max-w-full", "overflow-hidden"];
    expect(layout(block).filter((name) => !own.includes(name))).toEqual(layout(tab));
    for (const classes of [tab, block]) {
      expect(classes).toEqual(
        expect.arrayContaining(["h-10", "border", "rounded-pill", "text-sm"]),
      );
    }
  });

  it("keeps the fields' place from 1024 px and the one button's on a phone, as the closed bar does", async () => {
    api(TWO);
    const [frame, real] = [await loading(), await page()];

    const closed = (html: string): string[] =>
      classesAt(html, /<div [^>]*class="max-lg:hidden"[^>]*>/);
    expect(closed(frame)).toEqual(closed(real));
    // Five fields and the action, each in the box the page gives it.
    const boxes = (html: string): string[][] => {
      const fields = html.slice(html.search(part("fields")), html.search(part("list")));
      return [...fields.matchAll(/<div class="((?:col-span-2 )?flex [^"]*)"/g)].map(([, classes]) =>
        (classes ?? "").split(" "),
      );
    };
    expect(boxes(frame)).toEqual(boxes(real));
    expect(boxes(real)).toHaveLength(6);
  });
});

describe("the queue's colors (#780)", () => {
  it("are panel roles, never a deck token", () => {
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration|shadow)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of [
      "page.tsx",
      "loading.tsx",
      "filter-bar.tsx",
      "frame.ts",
      "status-badge.tsx",
      "contact-timer.tsx",
      "auto-refresh.tsx",
    ]) {
      const source = readFileSync(new URL(file, import.meta.url), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
      expect(source, file).not.toMatch(/@\/components\/ui\//);
      expect(source, file).not.toMatch(/\[#[0-9a-fA-F]{3,8}\]|rgba?\(|hsla?\(|oklch\(/);
    }
  });
});
