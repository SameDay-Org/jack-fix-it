// @vitest-environment jsdom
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
  notFound: () => {
    throw new Error("NEXT_NOT_FOUND");
  },
}));
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import { classesAt, layout } from "../../loading-test-helpers";
import { card, NOW, REQUEST_ID } from "../../queue/queue-test-helpers";
import { decoded, me, signIn } from "../../support/support-test-helpers";
import type { RequestCard } from "../../queue/queue";
import RequestLoading from "./loading";
import RequestPage from "./page";

const CARD = `/v1/admin/requests/${REQUEST_ID}`;
const NAME = `${"María Guadalupe ".repeat(5)}`.trim(); // 79 characters
const fetchMock = vi.fn<typeof fetch>();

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

function api(answer: RequestCard | null, locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me("agent", locale),
      [CARD]: () =>
        answer === null
          ? Response.json({ error: { code: "x" } }, { status: 500 })
          : Response.json(answer),
      "/v1/categories": () => Response.json([]),
    }),
  );
}

async function page(): Promise<string> {
  const params = Promise.resolve({ requestId: REQUEST_ID });
  return decoded(renderToStaticMarkup(await RequestPage({ params })));
}

async function loading(): Promise<string> {
  return decoded(renderToStaticMarkup(await RequestLoading()));
}

const part = (name: string): RegExp => new RegExp(`<[a-z]+ [^>]*data-part="${name}"[^>]*>`);
const words = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const dom = (html: string): Document => new DOMParser().parseFromString(html, "text/html");
const classes = (element: Element | null | undefined): string[] =>
  (element?.getAttribute("class") ?? "").split(" ");

/** Everything the card can show: a job, a note, a follow-up, a quote, every key fact. */
const FULL = card({
  urgency: "high",
  bucket: "waiting_customer",
  last_contact_at: "2026-11-07T14:29:30Z",
  next_action: "Call back at noon",
  notes: [
    {
      id: "1a1a1a1a-1111-4222-8333-944455556666",
      author: { id: "a9a9a9a9-1111-4222-8333-944455556666", name: "Sam" },
      body: "First call: no answer.",
      created_at: "2026-11-07T13:00:00Z",
    },
  ],
  followups: [
    {
      id: "2b2b2b2b-1111-4222-8333-944455556666",
      request_id: REQUEST_ID,
      assigned_to: { id: "a9a9a9a9-1111-4222-8333-944455556666", name: "Sam" },
      due_at: "2026-11-07T20:00:00Z",
      note: "Call back after lunch.",
      done_at: null,
    },
  ],
  job: {
    id: "10b0f3a5-1111-4222-8333-944455556681",
    status: "scheduled",
    scheduled_start_at: "2026-11-07T15:00:00Z",
    started_at: null,
    completed_at: null,
    confirmed_at: null,
    events: [
      {
        type: "created",
        from_status: null,
        to_status: "scheduled",
        by_system: true,
        created_at: "2026-11-06T10:00:00Z",
      },
    ],
  },
});

describe("the request card's layout", () => {
  it("has one header: the code as its only h1, the status, urgent and the tab under it", async () => {
    api(FULL);
    const html = await page();
    const doc = dom(html);

    const titles = [...doc.querySelectorAll("h1")].map((h1) => h1.textContent);
    expect(titles).toEqual(["JF-000181"]);
    const badges = doc.querySelector('[data-part="badges"]');
    expect(badges?.closest("p")?.previousElementSibling?.tagName).toBe("H1");
    expect(words(badges?.innerHTML ?? "").trim()).toBe("Received Urgent Waiting on customer");
  });

  it("says its key facts in one order, the next action across the row", async () => {
    api(FULL);
    const doc = dom(await page());

    const facts = doc.querySelector('dl[data-part="facts"]');
    const terms = [...(facts?.querySelectorAll("dt") ?? [])].map((dt) => dt.textContent);
    expect(terms).toEqual([
      "Category",
      "Created",
      "First contact",
      "Last contact",
      "The customer sees",
      "Next action",
    ]);
    const next = [...(facts?.querySelectorAll("dt") ?? [])].at(-1)?.parentElement;
    expect(classes(next)).toContain("col-span-full");
    expect(classes(next?.querySelector("dd"))).toEqual(
      expect.arrayContaining(["break-words", "whitespace-pre-wrap"]),
    );
  });

  it("keeps every part, each a section under its own heading, in today's order", async () => {
    api(FULL);
    const doc = dom(await page());

    const sections = [...doc.querySelectorAll("section[aria-labelledby]")]
      .map((section) => {
        const id = section.getAttribute("aria-labelledby") ?? "";
        const heading = section.querySelector(`#${id}`);
        return heading?.tagName === "H2" ? heading.textContent : null;
      })
      .filter((title) => title !== null);
    expect(sections).toEqual([
      "Actions",
      "Customer",
      "Who holds it",
      "Internal notes",
      "Follow-ups",
      "Request",
      "Quotes",
      "Job",
    ]);
  });

  it("puts the actions first, and who to call and who holds it beside the work from 1280 px", async () => {
    api(FULL);
    const doc = dom(await page());

    const columns = doc.querySelector('[data-part="columns"]');
    expect(classes(columns)).toEqual(
      expect.arrayContaining([
        "flex",
        "flex-col",
        "xl:grid",
        "xl:grid-cols-[minmax(0,1fr)_--spacing(80)]",
      ]),
    );
    // One column under 1280 px, in the order of the markup: the actions, the customer and the
    // holder, then the record's parts.
    const order = [...(columns?.children ?? [])].map(
      (child) => child.getAttribute("data-part") ?? child.querySelector("h2")?.textContent,
    );
    expect(order).toEqual(["Actions", "aside", "parts"]);
    const [actions, aside, parts] = [...(columns?.children ?? [])];
    expect(classes(actions)).toEqual(expect.arrayContaining(["xl:col-start-1", "xl:row-start-1"]));
    expect(classes(aside)).toEqual(
      expect.arrayContaining(["xl:col-start-2", "xl:row-span-2", "xl:row-start-1"]),
    );
    expect(classes(parts)).toEqual(expect.arrayContaining(["xl:col-start-1", "xl:row-start-2"]));
    expect(aside?.querySelector('a[href^="tel:"]')).not.toBeNull();
    expect(aside?.querySelector("form button")?.textContent).toBe(
      en.admin.requests.assignment.claim,
    );
  });

  it("draws no box inside a box: one raised surface per part, its rows only divided", async () => {
    api(FULL);
    const doc = dom(await page());

    const surfaces = [...doc.querySelectorAll(".bg-panel-raised.rounded-md")];
    expect(surfaces.length).toBeGreaterThanOrEqual(8);
    for (const surface of surfaces) {
      expect(surface.parentElement?.closest(".bg-panel-raised.rounded-md"), surface.tagName).toBe(
        null,
      );
    }
    for (const row of doc.querySelectorAll("li")) {
      expect(
        classes(row).filter((name) => /^(bg-|rounded-|shadow|ring-)/.test(name)),
        row.textContent ?? "",
      ).toEqual([]);
    }
  });

  it("shows money, counts and times in tabular numerals", async () => {
    api(FULL);
    const doc = dom(await page());

    const amount = [...doc.querySelectorAll("span")].find((span) => span.textContent === "$185.50");
    expect(classes(amount)).toContain("tabular-nums");
    const pending = [...doc.querySelectorAll("li")].find((li) =>
      li.textContent?.startsWith("Still being prepared"),
    );
    expect(classes(pending)).toContain("tabular-nums");
    expect(classes(doc.querySelector('[aria-labelledby="job-history"] ol'))).toContain(
      "tabular-nums",
    );
  });

  it("wraps an 80-character name and a pro's long name instead of cutting them", async () => {
    const quote = { ...card().quotes[0]!, pro_name: NAME };
    api(
      card({ customer: { ...card().customer, first_name: NAME, last_name: "X" }, quotes: [quote] }),
    );
    const doc = dom(await page());

    const name = [...doc.querySelectorAll("dd")].find((dd) => dd.textContent === `${NAME} X`);
    expect(classes(name)).toContain("break-words");
    const pro = [...doc.querySelectorAll("span")].find((span) => span.textContent === NAME);
    expect(classes(pro)).toContain("break-words");
    expect(doc.body.innerHTML).not.toMatch(/class="[^"]*\btruncate\b/);
  });

  it("says nothing yet in one muted sentence, with no empty box", async () => {
    api(card({ quotes: [], job: null, notes: [], media: [], media_pending: 0 }));
    const doc = dom(await page());

    for (const id of ["quotes-title", "job-title", "notes-title"]) {
      const section = doc.querySelector(`section[aria-labelledby="${id}"]`);
      expect(section?.querySelector(".bg-panel-raised"), id).toBeNull();
      expect(classes(section?.lastElementChild), id).toContain("text-panel-muted");
    }
  });

  it("is calm when the API fails: one sentence in an alert, a retry and the way back", async () => {
    api(null);
    const doc = dom(await page());

    const alert = doc.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain(en.admin.requests.loadError);
    expect(alert?.querySelector("a")?.getAttribute("href")).toBe(`/admin/requests/${REQUEST_ID}`);
    expect(alert?.querySelector("a")?.textContent).toBe(en.admin.queue.retry);
    expect(doc.querySelector('a[href="/admin/queue"]')?.textContent).toBe(en.admin.requests.back);
    expect(doc.querySelector("h1")).toBeNull();
  });

  it("names panel roles, never a deck token", () => {
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration|shadow)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of [
      "page.tsx",
      "loading.tsx",
      "section.tsx",
      "ops-controls.tsx",
      "ops-sections.tsx",
      "claim-control.tsx",
    ]) {
      const source = readFileSync(new URL(file, import.meta.url), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
      expect(source, file).not.toMatch(/@\/components\/ui\//);
      expect(source, file).not.toMatch(/\[#[0-9a-fA-F]{3,8}\]|rgba?\(|hsla?\(|oklch\(/);
    }
  });
});

describe("the request card's loading view", () => {
  it.each([
    ["en", en],
    ["es", es],
  ] as const)("is the page's frame, in %s: every heading in real words", async (locale, copy) => {
    api(FULL, locale);
    const html = await loading();
    const doc = dom(html);

    expect(doc.body.firstElementChild?.getAttribute("aria-busy")).toBe("true");
    const status = doc.querySelector('[role="status"]');
    expect(status?.textContent).toBe(copy.admin.requests.loading);
    expect(classes(status)).toContain("sr-only");
    expect(doc.querySelector('a[href="/admin/queue"]')?.textContent).toBe(copy.admin.requests.back);
    for (const heading of [
      copy.admin.requests.ops.title,
      copy.admin.requests.customer.title,
      copy.admin.requests.assignment.title,
      copy.admin.requests.ops.notes.title,
      copy.admin.requests.ops.followups.title,
      copy.admin.requests.request.title,
    ]) {
      expect(words(html), heading).toContain(heading);
    }
    // Nothing a reader could take for the request: no heading, no link but the way back.
    expect(doc.querySelector("h1, h2")).toBeNull();
    expect(doc.querySelectorAll("a")).toHaveLength(1);
  });

  it("has the page's boxes, one for one, so nothing moves when the card arrives", async () => {
    api(FULL);
    const [frame, real] = [await loading(), await page()];

    expect(classesAt(frame, /^<div[^>]*>/)).toEqual(classesAt(real, /^<div[^>]*>/));
    expect(classesAt(frame, /<a [^>]*>/)).toEqual(classesAt(real, /<a [^>]*>/));
    // PageHeader's box, and its title's column.
    const header = /<div class="flex flex-wrap items-start justify-between[^"]*"[^>]*>/;
    expect(layout(classesAt(frame, part("header")))).toEqual(layout(classesAt(real, header)));
    for (const name of ["facts", "columns", "aside", "parts"]) {
      expect(classesAt(frame, part(name)), name).toEqual(classesAt(real, part(name)));
    }
    const actions = /<[a-z]+ [^>]*class="[^"]*xl:row-start-1"[^>]*>/;
    expect(layout(classesAt(frame, part("actions")))).toEqual(layout(classesAt(real, actions)));
    // A key fact's box, a section's heading and its surface are the page's.
    const [inFrame, inPage] = [dom(frame), dom(real)];
    const first = (doc: Document, selector: string): string[] =>
      classes(doc.querySelector(selector));
    for (const selector of [
      '[data-part="facts"] > div',
      '[data-part="columns"] > :first-child > :first-child',
      '[data-part="columns"] > :first-child > :last-child',
      '[data-part="aside"] > :first-child > :last-child',
    ]) {
      expect(first(inFrame, selector), selector).toEqual(first(inPage, selector));
    }
  });
});
