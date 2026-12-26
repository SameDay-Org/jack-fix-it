import { readFileSync } from "node:fs";

import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PANEL, SECTION } from "@/components/panel/detail";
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
  notFound: () => {
    throw new Error("NEXT_NOT_FOUND");
  },
}));
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import { classesAt, layout } from "../../loading-test-helpers";
import { decoded, me, signIn } from "../../support/support-test-helpers";
import { document, OLD_DOCUMENT_ID, pro, PRO_ID } from "../pros-test-helpers";
import ProLoading from "./loading";
import ProPage from "./page";

const PRO = `/v1/admin/pros/${PRO_ID}`;
const fetchMock = vi.fn<typeof fetch>();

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

function api(one: () => Response, locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me("admin", locale), [PRO]: one }),
  );
}

async function page(): Promise<string> {
  return decoded(
    renderToStaticMarkup(await ProPage({ params: Promise.resolve({ proId: PRO_ID }) })),
  );
}

async function loading(): Promise<string> {
  return decoded(renderToStaticMarkup(await ProLoading()));
}

const part = (name: string): RegExp => new RegExp(`<[a-z0-9]+ [^>]*data-part="${name}"[^>]*>`);
const words = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
/** The opening tag of the element whose text is `text` (a button, a link): attributes in any order. */
const tagOf = (html: string, name: string, text: string): string =>
  new RegExp(`<${name}\\b[^>]*>(?=(?:<svg[\\s\\S]*?</svg>)?${text}</${name}>)`).exec(html)?.[0] ??
  "";
const classesIn = (tag: string): string[] => /class="([^"]*)"/.exec(tag)?.[1]?.split(" ") ?? [];
/** The markup from a part's opening tag to the next part's. */
const between = (html: string, from: string, to: string): string =>
  html.slice(html.search(part(from)), html.search(part(to)));

const DECIDED = pro({
  verification_status: "rejected",
  reviewed_at: "2026-11-08T09:00:00Z",
  rejection_reason: "The ID is blurry.",
  photo: { url: "https://storage.test.invalid/p.jpg?sig=x", expires_at: "2026-11-08T09:05:00Z" },
  documents: [document({ expires_on: "2020-01-31" })],
  history: [document({ id: OLD_DOCUMENT_ID, status: "rejected" })],
});

describe("the pro's page (#781)", () => {
  it("names the pro in its one heading, which takes the focus after a decision, the status under it", async () => {
    api(() => Response.json(pro()));
    const html = await page();

    expect(html.match(/<h1/g)).toHaveLength(1);
    const heading = /<h1 id="pro-name" tabindex="-1" class="([^"]*)">Lucía Ramírez<\/h1>/.exec(
      html,
    );
    expect(heading?.[1]?.split(" ")).toContain("focus-visible:outline-2");
    expect(heading?.[1]?.split(" ")).not.toContain("outline-none");
    const badges = /<span data-part="badges"[^>]*>([\s\S]*?)<\/span><span/.exec(html)?.[1] ?? "";
    expect(badges).toMatch(/class="[^"]*\bbg-panel-warning\b[^"]*">Pending<\/span>/);
    expect(words(html)).toContain(`Pending ${en.admin.pros.detail.legalNameHint}`);
  });

  it("says its key facts in one order, each name over its value, figures in tabular numerals", async () => {
    api(() => Response.json(DECIDED));
    const html = await page();

    const facts = /<dl data-part="facts"[\s\S]*?<\/dl>/.exec(html)?.[0] ?? "";
    // Two by two until 1280 px: a date takes two lines in a column under about 190 px.
    const grid = classesAt(html, part("facts"));
    expect(grid).toEqual(
      expect.arrayContaining(["rounded-md", "border", "bg-panel-raised", "grid", "grid-cols-2"]),
    );
    expect(grid).toEqual(
      expect.arrayContaining(["sm:grid-cols-2", "lg:grid-cols-2", "xl:grid-cols-4"]),
    );
    expect(grid).not.toEqual(expect.arrayContaining(["sm:grid-cols-3"]));
    expect(grid).not.toEqual(expect.arrayContaining(["lg:grid-cols-4"]));
    const { payouts, payoutsMissing, experience, categories, joined, decided, reason } =
      en.admin.pros.detail;
    const order = [
      `${payouts} ${payoutsMissing}`,
      `${experience} 9`,
      `${categories} Plumbing`,
      joined,
    ].map((fact) => words(facts).indexOf(fact));
    expect(order).not.toContain(-1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(facts).toMatch(/<dd class="[^"]*\btabular-nums\b[^"]*">9<\/dd>/);
    // Four for every pro, so the facts keep their rows and the page does not move under its
    // loading view; the last decision is read with the decision.
    expect(facts.match(/<dt /g)).toHaveLength(4);
    expect(facts).not.toContain(decided);
    const side = html.slice(html.search(part("side")));
    const panel = side.slice(0, side.indexOf("<button"));
    expect(words(panel)).toContain(`${decided} `);
    expect(words(panel)).toContain(`${reason} The ID is blurry.`);
  });

  it("puts what the decision reads first, and the decision beside it from 1280 px, after it under that", async () => {
    api(() => Response.json(DECIDED));
    const html = await page();

    expect(classesAt(html, part("columns"))).toEqual(
      expect.arrayContaining([
        "flex",
        "flex-col",
        "xl:grid",
        "xl:grid-cols-[minmax(0,1fr)_--spacing(80)]",
      ]),
    );
    const work = between(html, "work", "side");
    const side = html.slice(html.search(part("side")));
    // The documents, then the pro's own words and photo: both read before the decision.
    const read = [...work.matchAll(/<h2 id="([^"]+)"/g)].map(([, id]) => id);
    expect(read).toEqual(["documents-title", "pro-bio"]);
    expect(work).toContain(`>${en.admin.pros.detail.viewPhoto}<`);
    const titles = [...side.matchAll(/<h2 id="([^"]+)"/g)].map(([, id]) => id);
    expect(titles).toEqual(["decision-title", "areas-title"]);
    for (const id of [...read, ...titles]) {
      expect(html).toContain(`<section aria-labelledby="${id}"`);
    }
  });

  it("draws each document as a row of one surface, its file link 48 px tall to a finger", async () => {
    api(() => Response.json(DECIDED));
    const work = between(await page(), "work", "side");

    const lists = [...work.matchAll(/<ul class="([^"]*)">/g)].map(([, classes]) => classes);
    expect(lists).toEqual([
      "rounded-md border border-panel-line bg-panel-raised",
      "rounded-md border border-panel-line bg-panel-raised",
    ]);
    const row = classesAt(work, /<li[^>]*>/);
    expect(row).toEqual(expect.arrayContaining(["border-b", "last:border-b-0", "px-4", "py-4"]));
    const link = classesAt(work, /<a [^>]*target="_blank"[^>]*>/);
    // The link's reach stops short of the row's next part, so a tap on Approve never opens the file.
    const size = (classes: string[], prefix: string): number =>
      Number(classes.find((name) => name.startsWith(prefix))?.slice(prefix.length));
    expect(size(link, "after:-inset-y-")).toBeLessThan(size(row, "gap-"));
    expect(link).toEqual(
      expect.arrayContaining([
        "relative",
        "after:-inset-y-3.5",
        "lg:after:hidden",
        "focus-visible:outline-2",
      ]),
    );
    expect(link).not.toContain("outline-none");
    // A current document's heading takes the focus after its review; an earlier one is text.
    const heading = classesAt(work, /<h3 id="document-[^"]+" tabindex="-1"[^>]*>/);
    expect(heading).toContain("focus-visible:outline-2");
    expect(heading).not.toContain("outline-none");
    expect(work.match(/<h3 id="document-/g)).toHaveLength(1);
    expect(work).toMatch(/class="[^"]*\bbg-panel-warning\b[^"]*">Expired<\/span>/);
    expect(work).toMatch(/<h3 id="pro-history" class="[^"]*\buppercase\b/);
  });

  it("sets the decision on one panel, the kit's buttons, the approval still confirmed", async () => {
    api(() => Response.json(pro()));
    const html = await page();
    const side = html.slice(html.search(part("side")));

    expect(side).toContain(en.admin.pros.detail.blockers.title);
    // One panel under the heading and its sentence, holding the blockers and the buttons.
    const panel =
      /<section aria-labelledby="decision-title"[^>]*><div[^>]*>.*?<\/div><div class="([^"]*)">/.exec(
        side,
      );
    expect(panel?.[1]).toBe(PANEL);
    const inside = side.slice(
      side.indexOf(`<div class="${PANEL}">`),
      side.indexOf('id="areas-title"'),
    );
    expect(inside).toContain(en.admin.pros.detail.blockers.title);
    expect(inside).toContain(`>${en.admin.pros.detail.decision.approve}</button>`);
    const approve = tagOf(side, "button", en.admin.pros.detail.decision.approve);
    expect(approve).toContain('type="button"');
    expect(classesIn(approve)).toEqual(
      expect.arrayContaining(["min-h-12", "lg:min-h-10", "bg-panel-brand"]),
    );
    // A document's approval goes straight through, as before; the pro's asks first.
    const work = between(html, "work", "side");
    const document = tagOf(work, "button", en.admin.pros.detail.approveDocument);
    for (const attribute of ['type="submit"', 'name="decision"', 'value="approved"']) {
      expect(document).toContain(attribute);
    }
  });

  it("says a deleted pro's state where the decision would be, with no heading that offers one", async () => {
    api(() => Response.json(pro({ pro_deleted: true })));
    const side = (await page()).slice((await page()).search(part("side")));

    expect(side).toMatch(
      new RegExp(
        `^<div data-part="side"[^>]*><div class="${PANEL}"><p class="[^"]*\\bfont-semibold\\b[^"]*">${en.admin.pros.detail.deleted}</p>`,
      ),
    );
    expect(side).not.toContain("decision-title");

    // Its last decision is still said, in the notice's panel.
    api(() =>
      Response.json(
        pro({
          pro_deleted: true,
          reviewed_at: "2026-11-08T09:00:00Z",
          rejection_reason: "Blurry.",
        }),
      ),
    );
    const deleted = await page();
    const notice = deleted.slice(deleted.search(part("side")), deleted.indexOf('id="areas-title"'));
    expect(words(notice)).toContain(`${en.admin.pros.detail.decided} `);
    expect(words(notice)).toContain(`${en.admin.pros.detail.reason} Blurry.`);
  });

  it("shows the service areas as figures that wrap, and none in one sentence, with no box", async () => {
    api(() => Response.json(pro()));
    expect(await page()).toMatch(
      /<span class="[^"]*\btabular-nums\b[^"]*">33301 Fort Lauderdale<\/span>/,
    );
    // Side by side, wrapping: the panel's column is turned into rows (50 ZIPs make 50 lines else).
    const areas = /<div class="([^"]*)"><span class="[^"]*tabular-nums[^"]*">33301/.exec(
      await page(),
    );
    expect(areas?.[1]?.split(" ")).toEqual(
      expect.arrayContaining(["flex-row", "flex-wrap", "gap-1.5"]),
    );
    expect(areas?.[1]?.split(" ")).not.toContain("flex-col");

    api(() => Response.json(pro({ service_areas: [], bio: null })));
    const html = await page();
    expect(html).toContain(
      `<p class="text-sm text-panel-muted">${en.admin.pros.detail.noAreas}</p>`,
    );
    expect(html).not.toContain('aria-labelledby="pro-bio"');
  });

  it("says a failed load calmly, as an alert with a retry of the same pro and the way back", async () => {
    api(() => Response.json({ error: { code: "x" } }, { status: 500 }));
    const html = await page();

    const alert = /<div role="alert"[\s\S]*?<\/a>/.exec(html)?.[0] ?? "";
    expect(alert).toMatch(/<svg[^>]*class="[^"]*\btext-panel-danger\b/);
    expect(alert).toContain(en.admin.pros.detail.loadError);
    expect(alert).toMatch(
      new RegExp(`href="/admin/pros/${PRO_ID}"[^>]*>${en.admin.pros.retry}</a>`),
    );
    expect(tagOf(html, "a", en.admin.pros.detail.back)).toContain('href="/admin/pros"');
    expect(html).not.toContain("<h1");
  });
});

describe("the badge of one pro (#955)", () => {
  const STATUSES = ["pending", "approved", "rejected"] as const;
  it.each([
    ["en", ["Pending", "Approved", "Rejected"]],
    ["es", ["Pendiente", "Aprobado", "Rechazado"]],
  ] as const)("speaks of one, in %s, and its loading view too", async (locale, names) => {
    const badge = (html: string) => /data-part="badges"[^>]*><span[^>]*>([^<]*)</.exec(html)?.[1];
    for (const [nth, verification_status] of STATUSES.entries()) {
      api(() => Response.json(pro({ verification_status })), locale);
      expect(badge(await page())).toBe(names[nth]);
    }
    // The header's only: the place of each document below holds the same word.
    const places = between(await loading(), "header", "facts").matchAll(
      /data-skeleton="control"[^>]*><span class="invisible">([^<]*)</g,
    );
    expect([...places].map(([, name]) => name)).toEqual([names[0]]);
  });
});

describe("the pro page's loading view (#781)", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)("is the page's frame, in %s", async (locale, text) => {
    api(() => Response.json(pro()), locale);
    const html = await loading();

    expect(html).toMatch(/^<div class="[^"]*" aria-busy="true">/);
    expect(html).toContain(
      `<p role="status" class="sr-only">${text.admin.pros.detail.loading}</p>`,
    );
    expect(tagOf(html, "a", text.admin.pros.detail.back)).toContain('href="/admin/pros"');
    const { documents, filesNote, areas, decision, payouts, experience, categories, joined } =
      text.admin.pros.detail;
    for (const name of [documents, filesNote, areas, decision.title, decision.hint]) {
      expect(html).toContain(`<span class="invisible">${name}</span>`);
    }
    for (const name of [payouts, experience, categories, joined]) {
      expect(html).toContain(`<span class="invisible">${name}</span>`);
    }
    expect(html).not.toMatch(/<(button|input|select|textarea)\b/);
    expect(html).not.toMatch(/animate-(pulse|spin|bounce)/);
    // The creation time takes two lines in a phone's two columns, as the page's does.
    const created = new RegExp(
      `<span class="invisible">${joined}</span>(?:(?!<dt).)*?<div class="flex flex-col items-start">(.*?)</div>`,
    ).exec(html);
    expect(created?.[1]?.match(/data-skeleton="line"/g)).toHaveLength(2);
    expect(created?.[1]).toMatch(/<span[^>]*class="[^"]*\bsm:hidden\b[^"]*"[^>]*><\/span>$/);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes(PRO))).toBe(false);
  });

  it("has the page's boxes, one for one, so nothing moves when the pro arrives", async () => {
    api(() => Response.json(pro()));
    const [frame, real] = [await loading(), await page()];

    expect(classesAt(frame, /^<div[^>]*>/)).toEqual(classesAt(real, /^<div[^>]*>/));
    for (const name of ["facts", "columns", "work", "side"]) {
      expect(classesAt(frame, part(name)), name).toEqual(classesAt(real, part(name)));
    }
    const header = /<div class="([^"]*)"><div class="flex min-w-0 flex-col gap-1"><h1/.exec(real);
    expect(layout(classesAt(frame, part("header")))).toEqual(layout(header?.[1]?.split(" ") ?? []));
    const frameWork = between(frame, "work", "side");
    const realWork = between(real, "work", "side");
    expect(classesAt(frameWork, /<ul[^>]*>/)).toEqual(classesAt(realWork, /<ul[^>]*>/));
    expect(classesAt(frameWork, /<li[^>]*>/)).toEqual(classesAt(realWork, /<li[^>]*>/));
    // Each column's first part, and the decision's panel.
    const [frameSide, realSide] = [frame, real].map((html) =>
      html.slice(html.search(part("side"))),
    );
    for (const [name, frameHtml, realHtml] of [
      ["documents", frameWork, realWork],
      ["decision", frameSide, realSide],
    ] as const) {
      const box = /^<div[^>]*><(?:div|section)[^>]*class="([^"]*)"/;
      expect(box.exec(frameHtml)?.[1], name).toBe(SECTION);
      expect(box.exec(realHtml)?.[1], name).toBe(SECTION);
    }
    expect(frameSide).toContain(`<div class="${PANEL}"><div class="flex flex-wrap gap-2">`);
  });
});

describe("the pro page's colors (#781)", () => {
  it("are panel roles, never a deck token", () => {
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration|shadow)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of ["page.tsx", "loading.tsx", "frame.ts", "../decision-control.tsx"]) {
      const source = readFileSync(new URL(file, import.meta.url), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
      expect(source, file).not.toMatch(/@\/components\/ui\//);
      expect(source, file).not.toMatch(/\[#[0-9a-fA-F]{3,8}\]|rgba?\(|hsla?\(|oklch\(/);
    }
  });
});
