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

import { classesAt } from "../loading-test-helpers";
import { decoded, me, signIn } from "../support/support-test-helpers";
import type { DisputeItem } from "./disputes";
import { hoursAgo, NOW, summary } from "./disputes-test-helpers";
import DisputesLoading from "./loading";
import DisputesPage from "./page";

const fetchMock = vi.fn<typeof fetch>();
const NAME = `${"María Guadalupe ".repeat(5)}`.trim(); // 79 characters
const FIRST = "11111111-1111-4111-8111-111111111111";
const SECOND = "22222222-2222-4222-8222-222222222222";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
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

function api(disputes: DisputeItem[] | null, locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me("agent", locale),
      "/v1/admin/disputes": () =>
        disputes === null
          ? Response.json({ error: { code: "x" } }, { status: 500 })
          : Response.json({ disputes }),
    }),
  );
}

async function page(query: Record<string, string> = {}): Promise<string> {
  return decoded(
    renderToStaticMarkup(await DisputesPage({ searchParams: Promise.resolve(query) })),
  );
}

const part = (name: string): RegExp => new RegExp(`<[a-z]+ [^>]*data-part="${name}"[^>]*>`);
const rowsOf = (html: string): string[] => html.match(/<li[\s\S]*?<\/li>/g) ?? [];
const words = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

const TWO = [
  summary({ id: FIRST, public_code: "JFX-OLD1", opened_at: hoursAgo(50) }),
  summary({
    id: SECOND,
    public_code: "JFX-MID2",
    opened_at: hoursAgo(30),
    reason_code: "no_show",
    refund_failed: true,
  }),
];

describe("the disputes list's rows (#781)", () => {
  it("are one list, each row one link that covers it: one Tab stop per dispute", async () => {
    api(TWO);
    const rows = rowsOf(await page());

    expect(rows).toHaveLength(2);
    for (const [index, id] of [FIRST, SECOND].entries()) {
      const row = rows[index] ?? "";
      const links = row.match(/<a [^>]*>/g) ?? [];
      expect(links).toHaveLength(1);
      expect(links[0]).toContain(`href="/admin/disputes/${id}"`);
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

  it("say their facts in one order: what and who, why, where it stands, how long, the money", async () => {
    api(TWO);
    const row = words(rowsOf(await page())[1] ?? "");

    const order = [
      "JFX-MID2",
      "Customer and pro: Jamie · Dan",
      `Reason: ${en.admin.disputes.reason.no_show}`,
      `Status: ${en.admin.disputes.status.open}`,
      en.admin.disputes.refundFailed,
      "Opened 30 h ago · waiting long",
      "$132.50 / $100.00",
    ].map((fact) => row.indexOf(fact));
    expect(order).not.toContain(-1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });

  it("names the columns once for the eye from 1024 px, the customer first, and each fact in its row under that", async () => {
    api(TWO);
    const html = await page();

    const head = /<div aria-hidden="true" data-part="head"[^>]*>[\s\S]*?<\/div>\s*<\/div>/.exec(
      html,
    )?.[0];
    const { request, parties, status, age, money } = en.admin.disputes.columns;
    expect(words(head ?? "").trim()).toBe(`${request} · ${parties} ${status} ${age} ${money}`);
    expect(classesAt(html, part("head"))).toEqual(expect.arrayContaining(["hidden", "lg:flex"]));
    const labels = [...(rowsOf(html)[0] ?? "").matchAll(/<span class="([^"]*)">([^<]*)<\/span>/g)]
      .filter(([, classes]) => classes?.split(" ").includes("lg:sr-only"))
      .map(([, , label]) => label);
    // The wait says its own name ("Opened 3 h ago"): no "Opened" beside it to say it twice.
    expect(labels).toEqual([money]);
    expect(words(rowsOf(html)[0] ?? "")).not.toContain(`${age} ${age}`);
  });

  it("shows a resolved dispute's date alone, never under the name of its opening", async () => {
    api([summary({ status: "resolved", resolution: "released", resolved_at: hoursAgo(2) })]);
    const row = rowsOf(await page({ status: "resolved" }))[0] ?? "";

    expect(row).toContain(">Released to the pro<");
    expect(row).toMatch(/<time /);
    expect(words(row)).not.toContain(en.admin.disputes.columns.age);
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

  it("wrap 80-character names and long Spanish words instead of cutting them or widening the page", async () => {
    api(
      [summary({ customer_first_name: NAME, pro_first_name: NAME, customer_total_cents: null })],
      "es",
    );
    const row = rowsOf(await page())[0] ?? "";

    expect(row.split(NAME)).toHaveLength(3);
    expect(row).toContain(es.admin.disputes.notOnRecord);
    expect(row).not.toContain("truncate");
    expect(classesAt(row, /<a [^>]*>/)).toContain("break-words");
    // The facts never leave their columns: each may shrink and wrap.
    expect(classesAt(row, part("facts"))).toEqual(
      expect.arrayContaining(["lg:grid-cols-[minmax(0,1fr)_12.5rem_9rem]"]),
    );
  });

  it("set the code, the age and the money in tabular numerals, the money on the right", async () => {
    api(TWO);
    const html = await page();

    expect(html).toMatch(/<span class="tabular-nums">JFX-OLD1<\/span>/);
    expect(html).toMatch(/<span class="[^"]*\btabular-nums\b[^"]*">\$132\.50 \/ \$100\.00<\/span>/);
    expect(classesAt(html, /<span data-tone="late"[^>]*>/)).toContain("tabular-nums");
    // Open waits on the team: amber, with ink on it, and the word says it too.
    expect(html).toMatch(
      new RegExp(
        `<span class="[^"]*\\bbg-panel-warning\\b[^"]*">${en.admin.disputes.status.open}</span>`,
      ),
    );
    const money = [...html.matchAll(/<div class="([^"]*)"><span class="[^"]*lg:sr-only">/g)].map(
      ([, classes]) => classes?.split(" ") ?? [],
    );
    expect(money.at(-1)).toContain("lg:text-right");
  });
});

describe("the disputes list's toolbar (#781)", () => {
  it("holds the two views as tabs, in a bar that stays under the top bar and says its height", async () => {
    api(TWO);
    const html = await page({ status: "resolved" });

    expect(html).toMatch(/<div data-part="bar" data-sticks="true" class="sticky top-\[3\.5rem\] /);
    const bar = html.slice(html.search(part("bar")), html.search(part("list")));
    const tabs = bar.match(/<a [^>]*>/g) ?? [];
    expect(tabs).toHaveLength(2);
    expect(tabs.filter((tab) => tab.includes('aria-current="true"'))).toEqual([
      expect.stringContaining('href="/admin/disputes?status=resolved"'),
    ]);
    for (const tab of tabs) {
      expect(tab).toContain("focus-visible:outline-2");
      expect(tab).not.toContain("outline-none");
    }
    // No counts: the API does not give them for disputes.
    expect(bar).not.toContain("tabular-nums");
  });
});

describe("the disputes list's states (#781)", () => {
  it.each([
    [{}, en.admin.disputes.empty.open],
    [{ status: "resolved" }, en.admin.disputes.empty.resolved],
  ])("says an empty view in one sentence, with no alert and no table (%o)", async (query, text) => {
    api([]);
    const html = await page(query);

    expect(html).toMatch(new RegExp(`<p class="[^"]*\\bfont-semibold\\b[^"]*">${text}</p>`));
    expect(html).not.toContain('role="alert"');
    expect(html).not.toMatch(/data-part="(list|head)"/);
    expect(html).toMatch(part("tabs"));
  });

  it("says a failed load calmly, as an alert with a retry of the same view, and keeps the tabs", async () => {
    api(null);
    const html = await page({ status: "resolved" });

    const alert = /<div role="alert"[\s\S]*?<\/a>/.exec(html)?.[0] ?? "";
    expect(alert).toMatch(/<svg[^>]*class="[^"]*\btext-panel-danger\b/);
    expect(alert).toContain(en.admin.disputes.loadError);
    expect(alert).toMatch(
      new RegExp(`href="/admin/disputes\\?status=resolved"[^>]*>${en.admin.disputes.retry}`),
    );
    expect(html).toMatch(part("tabs"));
    expect(html).not.toMatch(part("list"));
  });
});

describe("the disputes list's loading view (#781)", () => {
  it("has a tab's box for each tab's block, so the bar does not move when the page arrives", async () => {
    api(TWO);
    const [frame, real] = [
      decoded(renderToStaticMarkup(await DisputesLoading())),
      await page({ status: "resolved" }),
    ];

    expect(classesAt(frame, part("bar"))).toEqual(classesAt(real, part("bar")));
    const tab = classesAt(real, /<a [^>]*href="\/admin\/disputes\?status=resolved"[^>]*>/);
    const block = classesAt(frame, /<span [^>]*data-skeleton="control"[^>]*>/);
    for (const name of ["h-10", "border", "rounded-pill", "px-3.5", "text-sm", "font-semibold"]) {
      expect(tab, name).toContain(name);
      expect(block, name).toContain(name);
    }
  });
});

describe("the disputes list's colors (#781)", () => {
  it("are panel roles, never a deck token", () => {
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration|shadow)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of [
      "page.tsx",
      "loading.tsx",
      "frame.ts",
      "status-badge.tsx",
      "age-timer.tsx",
    ]) {
      const source = readFileSync(new URL(file, import.meta.url), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
      expect(source, file).not.toMatch(/@\/components\/ui\//);
      expect(source, file).not.toMatch(/\[#[0-9a-fA-F]{3,8}\]|rgba?\(|hsla?\(|oklch\(/);
    }
  });
});
