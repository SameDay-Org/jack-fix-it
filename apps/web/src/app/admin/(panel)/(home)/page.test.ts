import { readFileSync } from "node:fs";

import type { ComponentProps } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, routeFetch, user } from "@/lib/test-helpers";

const { jar } = vi.hoisted(() => ({ jar: { current: null as unknown } }));

vi.mock("next/headers", () => ({
  cookies: async () => jar.current,
  headers: async () => new Headers(),
}));
vi.mock("next/navigation", async () => {
  const { RedirectSignal: Signal } = await import("@/lib/test-helpers");
  return {
    redirect: (url: string) => {
      throw new Signal(url);
    },
    useRouter: () => ({ refresh: () => undefined }),
  };
});

// The client pieces that render nothing on the server: here they show what the page gave them.
vi.mock("./title-count", async () => {
  const { createElement } = await import("react");
  type Props = { title: string; count: number | null; version: string | null };
  return {
    TitleCount: ({ title, count, version }: Props) =>
      createElement("i", { "data-title": title, "data-count": count, "data-version": version }),
  };
});
vi.mock("@/components/panel/shell-slots", async () => {
  const { createElement } = await import("react");
  return { PanelUpdated: ({ at }: { at: string }) => createElement("i", { "data-updated": at }) };
});

import { ACCESS_TOKEN, decoded, me, requestsTo, signIn } from "../support/support-test-helpers";

import type { HomeBoard } from "./board";
import type { HomeAnswer } from "./home";
import { answer, card, failed, item, minutesAgo, NOW, PLUMBING, quiet } from "./home-test-helpers";
import PanelHome, { generateMetadata } from "./page";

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

function api(board: HomeAnswer | null, who: () => Response = () => me("agent")): void {
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": who,
      "/v1/admin/home": () =>
        board === null
          ? Response.json({ error: { code: "x" } }, { status: 500 })
          : Response.json(board),
    }),
  );
}

const raw = async () => renderToStaticMarkup(await PanelHome());
/** What the page hands the open board (the client component it returns). */
const handed = (element: Awaited<ReturnType<typeof PanelHome>>) =>
  element.props as ComponentProps<typeof HomeBoard>;
const page = async () => decoded(await raw());
const words = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const sectionOf = (html: string, key: string): string =>
  new RegExp(`<section[^>]*data-card="${key}"[\\s\\S]*?</section>`).exec(html)?.[0] ?? "";

/** A board with something in every card it knows. */
function busy(): HomeAnswer {
  return answer([
    card("requests_waiting", {
      count: 7,
      target_seconds: 900,
      oldest_at: minutesAgo(23),
      items: [
        item("r1", {
          badge: "urgent",
          created_at: minutesAgo(23),
          label: { category: PLUMBING, city: "Miami" },
        }),
        item("r2", { badge: "new", created_at: minutesAgo(2), label: { city: "Doral" } }),
      ],
    }),
    failed("requests_stalled"),
    card("followups_due", {
      count: 1,
      oldest_at: minutesAgo(60),
      items: [item("f1", { due_at: minutesAgo(60), label: { request_code: "JFX-7Q2M" } })],
    }),
    card("pros_pending", {
      count: 1,
      target_seconds: 172_800,
      items: [
        item("p1", {
          badge: "new",
          href_path: "/admin/pros/p1",
          label: { first_name: "Dana", category: PLUMBING },
        }),
      ],
    }),
    card("documents_review"),
    card("disputes_open", {
      count: 2,
      target_seconds: 86_400,
      items: [
        item("d1", {
          badge: "new",
          href_path: "/admin/disputes/d1",
          label: { request_code: "JFX-1" },
        }),
      ],
    }),
    card("support_open", {
      count: 1,
      target_seconds: 86_400,
      items: [item("t1", { href_path: "https://elsewhere.invalid/t1", label: { topic: "job" } })],
    }),
    failed("chats_waiting"),
  ]);
}

describe("the panel's home (#778)", () => {
  it("is where an agent lands too: no more redirect to the queue", async () => {
    api(quiet());
    expect(await page()).toMatch(/<h1[^>]*>Hello, /);
  });

  it("reads the board once, with the staff member's sign-in", async () => {
    api(quiet());
    await page();

    const reads = requestsTo(fetchMock.mock.calls, "/v1/admin/home");
    expect(reads).toHaveLength(1);
    expect(new Headers(reads[0]?.init?.headers).get("Authorization")).toBe(
      `Bearer ${ACCESS_TOKEN}`,
    );
  });

  it("greets by first name in its one h1, the email only when the name is missing", async () => {
    api(quiet(), () => Response.json(user("admin", { first_name: " Sam " })));
    const html = await page();
    expect(html).toMatch(/<h1[^>]*>Hello, Sam\.<\/h1>/);
    expect(html.match(/<h1\b/g)).toHaveLength(1);
    expect(html).not.toContain("staff.probe@example.com");

    for (const first_name of [null, "   "]) {
      api(quiet(), () => Response.json(user("admin", { first_name })));
      expect(await page()).toContain("Hello, staff.probe@example.com.<");
    }
  });

  it("shows the reader's own numbers, a dash for one the API could not read", async () => {
    api(answer([card("support_open", { count: 1 })], { followups_due: null }));
    const text = words(await page());

    expect(text).toContain("Requests you hold 2");
    expect(text).toContain("Your follow-ups due — Not available");
    expect(text).toContain("Closed today 4");
    expect(await page()).toMatch(
      /<span aria-hidden="true">—<\/span><span class="sr-only">Not available<\/span>/,
    );
  });

  it("draws the cards it knows in the API's order, each a region named by its heading", async () => {
    api(busy());
    const html = await page();

    const keys = [...html.matchAll(/<section[^>]*data-card="([a-z_]+)"/g)].map(([, key]) => key);
    expect(keys).toEqual([
      "requests_waiting",
      "followups_due",
      "pros_pending",
      "documents_review",
      "disputes_open",
      "support_open",
    ]);
    const requests = sectionOf(html, "requests_waiting");
    expect(requests).toMatch(/aria-labelledby="home-card-requests_waiting"/);
    expect(requests).toMatch(/<h2 id="home-card-requests_waiting"[^>]*>New requests<\/h2>/);
  });

  it("puts the cards that hold an urgent row first, the API's order inside each group", async () => {
    api(
      answer([
        card("requests_waiting", { target_seconds: 900, items: [item("r1", { badge: "new" })] }),
        card("followups_due"),
        card("disputes_open", { target_seconds: 86_400, items: [item("d1", { badge: "urgent" })] }),
        // Eight tickets, newest first: the one a day and an hour old is not among the rows.
        card("support_open", {
          count: 8,
          target_seconds: 86_400,
          oldest_at: minutesAgo(25 * 60),
          items: [item("t1", { badge: "new" })],
        }),
      ]),
    );

    const html = await page();
    const keys = [...html.matchAll(/<section[^>]*data-card="([a-z_]+)"/g)].map(([, key]) => key);
    expect(keys).toEqual(["disputes_open", "support_open", "requests_waiting", "followups_due"]);
  });

  it("gives each card its count, how long its oldest row waited, and the way to its list", async () => {
    api(busy());
    const requests = sectionOf(await page(), "requests_waiting");

    expect(words(requests)).toContain("7 requests waiting");
    expect(words(requests)).toContain("Waiting longest: 23 min");
    expect(requests).toMatch(/<a[^>]*href="\/admin\/queue"[^>]*>See all<span[^>]*>: New requests/);
  });

  it("lists the five rows the API sends, each a link to its page, with its age and marker", async () => {
    const board = busy();
    const requests0 = board.cards[0];
    if (requests0) {
      requests0.items.push(item("r3"), item("r4"), item("r5"));
    }
    api(board);
    const requests = sectionOf(await page(), "requests_waiting");

    const rows = requests.match(/<li[\s\S]*?<\/li>/g) ?? [];
    expect(rows).toHaveLength(5);
    expect(rows.map((row) => /href="([^"]+)"/.exec(row)?.[1])).toEqual(
      ["r1", "r2", "r3", "r4", "r5"].map((id) => `/admin/requests/${id}`),
    );
    expect(rows[0]).toMatch(/<a[^>]*href="\/admin\/requests\/r1"[^>]*>Plumbing in Miami<\/a>/);
    expect(words(rows[0] ?? "")).toContain("23 min ago");
    expect(words(rows[0] ?? "")).toContain("Urgent");
    expect(rows[1]).toMatch(/href="\/admin\/requests\/r2"[^>]*>Request in Doral</);
    expect(words(rows[1] ?? "")).toContain("New");
  });

  it("names every card's rows from their facts", async () => {
    api(busy());
    const html = await page();

    expect(sectionOf(html, "followups_due")).toContain(">Follow-up on JFX-7Q2M<");
    expect(words(sectionOf(html, "followups_due"))).toContain("Due 1 h ago");
    expect(sectionOf(html, "pros_pending")).toMatch(
      /href="\/admin\/pros\/p1"[^>]*>Dana, Plumbing</,
    );
    expect(sectionOf(html, "disputes_open")).toMatch(
      /href="\/admin\/disputes\/d1"[^>]*>Dispute on JFX-1</,
    );
  });

  it("does not follow a row's link that leaves the panel", async () => {
    api(busy());
    const support = sectionOf(await page(), "support_open");

    expect(support).not.toContain("elsewhere.invalid");
    expect(support).toMatch(/<p[^>]*>Job<\/p>/);
  });

  it("says one quiet line on a card with nothing waiting, among busy ones", async () => {
    api(busy());
    const documents = sectionOf(await page(), "documents_review");

    expect(words(documents)).toContain("0 documents waiting");
    expect(documents).toContain(">No document is waiting.<");
    expect(documents).not.toContain("<li");
  });

  it("gives the documents card no See all: no list holds every document waiting", async () => {
    api(busy());
    const html = await page();

    expect(sectionOf(html, "documents_review")).not.toContain("See all");
    expect(html.match(/>See all<span/g)).toHaveLength(5);
  });

  it("never says nothing needs you while a card could not be read", async () => {
    const board = quiet();
    board.cards[0] = failed("requests_waiting");
    api(board);
    const html = await page();

    expect(html).toContain("Some boards could not be read; they try again by themselves.");
    expect(html).not.toContain("Nothing needs you");
    expect(html).not.toContain("All clear");

    const busier = busy();
    busier.cards[3] = failed("pros_pending");
    api(busier);
    expect(await page()).toContain(
      "11 things need you. Some boards could not be read; they try again by themselves.",
    );
  });

  it("hands the open board how it reads again: every 10 s, 60 s when slow, from the settings", async () => {
    api(busy());
    expect(handed(await PanelHome()).reading).toEqual({
      everyMs: 10_000,
      slowMs: 60_000,
      signInPath: "/admin/login",
    });
    vi.stubEnv("HOME_REFRESH_SECONDS", "5");
    vi.stubEnv("HOME_REFRESH_MAX_SECONDS", "90");
    expect(handed(await PanelHome()).reading).toMatchObject({ everyMs: 5000, slowMs: 90_000 });
  });

  it("hands it the board it read, or none, and only the board's sentences in the reader's language", async () => {
    const board = busy();
    api(board, () => me("agent", "es"));
    const given = handed(await PanelHome());
    expect(given.initial).toEqual(board);
    expect(given.locale).toBe("es");
    expect(given.words["admin.home.seeAll"]).toBe("Ver todo");
    expect(Object.keys(given.words).every((key) => /^admin\.(home|pros|support)\./.test(key))).toBe(
      true,
    );
    api(null);
    expect(handed(await PanelHome()).initial).toBeNull();
  });

  it("hands the browser no token: nothing of the sign-in is in what the board is given", async () => {
    api(busy());
    const given = JSON.stringify(handed(await PanelHome()));
    for (const secret of [ACCESS_TOKEN, "rt-support-probe", "Bearer", "jfi_"]) {
      expect(given).not.toContain(secret);
    }
  });

  it("is not read again for the board: the page starts no refresh of itself", () => {
    const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
    const board = readFileSync(new URL("./board.tsx", import.meta.url), "utf8");
    expect(source + board).not.toMatch(/AutoRefresh|auto-refresh/);
  });

  it("tells the top bar when the board was read, after a good read only", async () => {
    api(busy());
    expect(await page()).toContain(`data-updated="${NOW.toISOString()}"`);
    api(null);
    expect(await page()).not.toContain("data-updated");
  });

  it("leaves out the cards that are not built yet and a card whose source failed", async () => {
    const board = busy();
    board.cards[3] = failed("pros_pending");
    api(board);
    const html = await page();

    expect(html).not.toContain('data-card="requests_stalled"');
    expect(html).not.toContain('data-card="chats_waiting"');
    expect(html).not.toContain('data-card="pros_pending"');
  });

  it("says all clear, once, when nothing waits anywhere", async () => {
    api(quiet());
    const html = await page();

    expect(html.match(/>All clear</g)).toHaveLength(1);
    expect(html).toContain("Nothing needs you right now.");
    expect(html).not.toContain('<section aria-labelledby="home-card');
  });

  it("says how many things wait in total under the greeting", async () => {
    api(busy());
    expect(await page()).toContain("12 things need you.");
  });

  it("shows the error state with a retry when the board cannot be read, and no total", async () => {
    api(null);
    const html = await page();

    expect(html).toContain("The board could not be read.");
    expect(html).toMatch(/<a[^>]*href="\/admin"[^>]*>Try again<\/a>/);
    expect(html).not.toContain("need you");
    expect(words(html)).toContain("Requests you hold —");
  });

  it("shows the error state when no card it knows could be read", async () => {
    api(answer([failed("requests_waiting"), failed("support_open")]));
    const html = await page();

    expect(html).toContain("The board could not be read.");
    expect(html).not.toContain("All clear");
  });

  it("writes what the API sends as text, never as markup, and a first name whole (Vault N3)", async () => {
    const name = "Ana-María 305-555-0142 <b>x</b> ".repeat(3).trim();
    const board = answer([
      card("pros_pending", {
        count: 1,
        items: [
          item("p1", {
            href_path: "/admin/pros/p1",
            label: { first_name: name, city: "<img src=x onerror=alert(1)>" },
          }),
        ],
      }),
      card("requests_waiting", {
        count: 1,
        items: [item("r1", { label: { city: "<script>alert(1)</script>" } })],
      }),
    ]);
    api(board);
    const html = await raw();

    expect(html).not.toMatch(/<(b|img|script)\b/);
    expect(html).toContain("Ana-María 305-555-0142 &lt;b&gt;x&lt;/b&gt; Ana-María");
    expect(decoded(html)).toContain(`>${name}<`);
    // On as many lines as it takes: no ellipsis cuts it.
    expect(/<a[^>]*href="\/admin\/pros\/p1"[^>]*>/.exec(html)?.[0]).toMatch(/break-words/);
    expect(html).not.toMatch(/<a[^>]*class="[^"]*\btruncate\b/);
    expect(html).toContain("Request in &lt;script&gt;");
  });

  it("speaks Spanish, plurals included", async () => {
    api(busy(), () => me("agent", "es"));
    const html = await page();

    expect(html).toMatch(/<h1[^>]*>Hola, /);
    expect(html).toContain("12 cosas te necesitan.");
    expect(sectionOf(html, "requests_waiting")).toContain(">Solicitudes nuevas<");
    expect(words(sectionOf(html, "requests_waiting"))).toContain("7 solicitudes en espera");
    expect(words(sectionOf(html, "followups_due"))).toContain("1 seguimiento pendiente");
    expect(sectionOf(html, "requests_waiting")).toContain(">Plomería en Miami<");
    expect(sectionOf(html, "requests_waiting")).toMatch(/>Ver todo<span[^>]*>: Solicitudes nuevas/);
    expect(words(sectionOf(html, "requests_waiting"))).toContain("Urgente");
  });
});

describe("the home's tab title (#778)", () => {
  it("gets what waits and the board's version in the browser, from the page's one read", async () => {
    api(busy());
    const html = await page();
    expect(html).toContain('data-title="John Got It Operations"');
    expect(html).toContain('data-count="12"');
    expect(html).toContain('data-version="v1"');
    expect(requestsTo(fetchMock.mock.calls, "/v1/admin/home")).toHaveLength(1);
  });

  it("gets no count and no version when the board cannot be read", async () => {
    for (const board of [null, answer([failed("requests_waiting")])]) {
      api(board);
      const html = await page();
      expect(html).toContain('data-title="John Got It Operations"');
      expect(html).not.toMatch(/data-count|data-version/);
    }
  });

  it("names the panel in the reader's language", async () => {
    api(busy());
    expect((await generateMetadata()).title).toBe("John Got It Operations");
    api(busy(), () => me("agent", "es"));
    expect((await generateMetadata()).title).toBe("Operaciones de John Got It");
  });

  it("reads no board: the prefetch of the Home link makes it on every panel page (Vault N4)", async () => {
    api(busy());
    await generateMetadata();
    expect(requestsTo(fetchMock.mock.calls, "/v1/admin/home")).toHaveLength(0);
  });
});

/** The home paints with the panel's roles only (docs/design/panel.md), as the kit does. */
describe("the home's colors", () => {
  it("are panel roles, never a deck token", () => {
    const deck =
      /\b(bg|text|border|ring|outline|from|via|to|fill|stroke|divide|decoration)-(navy|green|gray|white|black|danger|success|warning)\b/;
    for (const file of ["page.tsx", "card.tsx", "loading.tsx", "greeting.tsx", "frame.ts"]) {
      const source = readFileSync(new URL(`./${file}`, import.meta.url), "utf8");
      expect(deck.exec(source)?.[0], file).toBeUndefined();
    }
  });
});
