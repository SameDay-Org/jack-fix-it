import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeCookieJar, RedirectSignal, routeFetch } from "@/lib/test-helpers";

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
  };
});
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import SupportPage from "./page";
import {
  ACCESS_TOKEN,
  decoded,
  item,
  JOB_ID,
  me,
  MESSAGE,
  requestsTo,
  signIn,
  TICKET_ID,
} from "./support-test-helpers";

const TICKETS = "/v1/admin/support/tickets";
const OTHER_ID = "9d8c7b6a-1111-4222-8333-044455556666";
const fetchMock = vi.fn<typeof fetch>();
let cookies: FakeCookieJar;

beforeEach(() => {
  cookies = new FakeCookieJar();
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

function api(tickets: () => Response, locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me("agent", locale), [TICKETS]: tickets }),
  );
}

async function render(query: Record<string, string | string[]> = {}): Promise<string> {
  return decoded(renderToStaticMarkup(await SupportPage({ searchParams: Promise.resolve(query) })));
}

function listRequest(): { url: URL; init: RequestInit | undefined } {
  const [request] = requestsTo(fetchMock.mock.calls, TICKETS);
  if (!request) throw new Error("the list was not requested");
  return request;
}

describe("support list page", () => {
  it("lists the open tickets with the staff session's token", async () => {
    api(() =>
      Response.json({
        items: [
          item({
            job_id: JOB_ID,
            job_request_id: "5e9d0c1b-1111-4222-8333-944455556666",
            job_request_code: "JF-000102",
          }),
          item({ id: OTHER_ID, user_first_name: null, role: "pro", topic: "app_problem" }),
          // A job the API names no request for: no badge either.
          item({ id: "9a9a9a9a-1111-4222-8333-944455556666", job_id: JOB_ID }),
        ],
        next_cursor: null,
      }),
    );

    const page = await render();

    const { url, init } = listRequest();
    expect(url.search).toBe("?status=open");
    expect(new Headers(init?.headers).get("Authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    expect(init?.cache).toBe("no-store");
    for (const text of ["Support", "Ana", "Customer", "Payment", "About a job", "Open"]) {
      expect(page).toContain(text);
    }
    for (const text of ["No name on file", "Pro", "App problem"]) expect(page).toContain(text);
    // The job by its request code (#503), never its raw id; nothing for the ticket without one.
    expect(page).toContain("JF-000102");
    expect(page).not.toContain(JOB_ID);
    expect(page.match(/About a job/g)).toHaveLength(1);
    expect(page).toContain(`href="/admin/support/${TICKET_ID}"`);
    expect(page).toContain(`href="/admin/support/${OTHER_ID}"`);
    // The filter in use is marked, and the time carries its zone.
    const current = (page.match(/<a [^>]*>/g) ?? []).filter((a) =>
      a.includes('aria-current="true"'),
    );
    expect(current).toHaveLength(1);
    expect(current[0]).toContain('href="/admin/support"');
    expect(page).toContain("Nov 7, 2026, 2:30 PM UTC");
    expect(page).not.toContain("Older tickets");
    // Neither the token nor a message is ever in the page.
    expect(page).not.toContain(ACCESS_TOKEN);
    expect(page).not.toContain(MESSAGE);
  });

  it.each([
    [{ status: "closed" }, "?status=closed"],
    [{ status: "in_progress" }, "?status=in_progress"],
    [{ status: "all" }, ""],
    [{ status: "archived" }, "?status=open"],
    [{ status: ["closed", "all"] }, "?status=open"],
    [{ status: "closed", cursor: "abc-123" }, "?status=closed&cursor=abc-123"],
  ])("asks the API for the filter in the URL (%j)", async (query, search) => {
    api(() => Response.json({ items: [], next_cursor: null }));

    await render(query);

    expect(listRequest().url.search).toBe(search);
  });

  it("links to the older tickets and back to the newest", async () => {
    api(() => Response.json({ items: [item({ status: "closed" })], next_cursor: "next/cur+sor" }));

    const page = await render({ status: "closed", cursor: "abc-123" });

    expect(page).toContain('href="/admin/support?status=closed&cursor=next%2Fcur%2Bsor"');
    expect(page).toContain("Older tickets");
    expect(page).toMatch(/<a[^>]*href="\/admin\/support\?status=closed"[^>]*>Back to the newest/);
  });

  it.each([
    [{}, "No open tickets."],
    [{ status: "in_progress" }, "No tickets in progress."],
    [{ status: "closed" }, "No closed tickets."],
    [{ status: "all" }, "No tickets yet."],
  ])("shows the empty state of the filter (%j)", async (query, text) => {
    api(() => Response.json({ items: [], next_cursor: null }));

    expect(await render(query)).toContain(text);
  });

  it("offers the way back from a page past the last one", async () => {
    // The older tickets changed status since the cursor was issued: not "no tickets".
    api(() => Response.json({ items: [], next_cursor: null }));

    const page = await render({ status: "closed", cursor: "abc-123" });

    expect(page).toContain("No older tickets.");
    expect(page).not.toContain("No closed tickets.");
    expect(page).toMatch(/<a[^>]*href="\/admin\/support\?status=closed"[^>]*>Back to the newest/);
  });

  it.each([
    ["the API fails", () => Response.json({ error: { code: "internal_error" } }, { status: 500 })],
    ["the cursor is refused", () => Response.json({ error: { code: "x" } }, { status: 422 })],
    [
      "the network fails",
      () => {
        throw new TypeError("fetch failed");
      },
    ],
  ])("shows the error state with a way to retry when %s", async (_, tickets) => {
    api(tickets);

    const page = await render({ status: "closed", cursor: "abc-123" });

    expect(page).toContain('role="alert"');
    expect(page).toContain("We couldn't load the tickets. Try again in a moment.");
    expect(page).toMatch(/<a[^>]*href="\/admin\/support\?status=closed"[^>]*>Try again/);
  });

  it("says Deleted user for a deleted account's ticket (#97)", async () => {
    api(() =>
      Response.json({
        items: [item({ user_first_name: null, user_deleted: true })],
        next_cursor: null,
      }),
    );
    const page = await render();
    expect(page).toContain("Deleted user");
    expect(page).not.toContain("No name on file");
  });

  it("marks a ticket the team answered, and only that one (#776)", async () => {
    api(() =>
      Response.json({
        items: [
          item({ reply_count: 1, status: "in_progress" }),
          item({ id: "1f3a5c1e-1111-4222-8333-944455556666", reply_count: 0 }),
        ],
        next_cursor: null,
      }),
    );
    const page = await render();

    // Twice in the markup, once on any screen: each copy is hidden where the other shows.
    expect(page.split("Answered")).toHaveLength(3);
    // From md up: in the status cell, after the badge.
    const beside =
      /<span class="[^"]*\bflex-wrap\b[^"]*\bmd:order-last\b[^"]*"><span[^>]*>In progress<\/span><span class="([^"]*)"><svg[^>]*aria-hidden="true"[^>]*>.*?<\/svg>Answered<\/span><\/span>/;
    expect(beside.exec(page)?.[1]?.split(" ")).toContain("max-md:hidden");
    // On a phone: at the end of the date's line (B2 of #862). Beside the status it took the
    // first line's room from the writer's name, the only thing there that gives way.
    const below =
      /<time[^>]*>[^<]*<\/time><\/span><span class="([^"]*)"><svg[^>]*aria-hidden="true"[^>]*>.*?<\/svg><span>Answered<\/span><\/span><\/span><\/a>/;
    const classes = below.exec(page)?.[1]?.split(" ") ?? [];
    expect(classes).toContain("md:hidden");
    // One line high at any width: the word wraps out of sight before the row grows.
    expect(classes).toEqual(expect.arrayContaining(["h-[1lh]", "flex-wrap", "overflow-hidden"]));
  });

  it.each([
    ["en", "Needs a reply", "Answered"],
    ["es", "Por responder", "Respondido"],
  ] as const)(
    "marks a ticket whose person wrote last, in place of the team's marker (%s, #878)",
    async (locale, needsReply, answered) => {
      api(
        () =>
          Response.json({
            items: [
              // They answered the team's reply. A reply that was refused since changes nothing.
              item({ reply_count: 2, inbound_count: 1, needs_reply: true }),
              // The team wrote back since.
              item({ id: OTHER_ID, reply_count: 2, inbound_count: 1, status: "in_progress" }),
              // Nobody wrote anything after the message.
              item({ id: "9a9a9a9a-1111-4222-8333-944455556666" }),
            ],
            next_cursor: null,
          }),
        locale,
      );

      const rows = (await render()).split("<li>").slice(1);

      expect(rows).toHaveLength(3);
      // Twice in the markup of its row, once on any screen, as the other marker.
      expect(rows.map((row) => row.split(needsReply).length - 1)).toEqual([2, 0, 0]);
      expect(rows.map((row) => row.split(answered).length - 1)).toEqual([0, 2, 0]);
      const [marks, others] = rows.map((row) =>
        [...row.matchAll(/<span class="([^"]*)"><svg[^>]*aria-hidden="true"/g)].map(([, classes]) =>
          (classes ?? "").split(" "),
        ),
      );
      const [beside, below] = marks ?? [];
      expect(beside).toContain("max-md:hidden");
      expect(below).toContain("md:hidden");
      // It waits on the team, so it is drawn in ink, not in the grey of the other.
      for (const classes of [beside, below]) expect(classes).toContain("text-navy-900");
      expect(others).toHaveLength(2);
      for (const classes of others ?? []) expect(classes).toContain("text-gray-500");
      // Its words are never out of sight, as the other's are on the narrowest phone.
      expect(below).not.toContain("overflow-hidden");
      expect(below).not.toContain("h-[1lh]");
    },
  );

  it("keeps a visitor's contact and message off the list (#710)", async () => {
    // As if the API sent more than the list's schema: the list still shows none of it.
    const visitor = {
      ...item({ user_id: null, user_first_name: null, role: "visitor" }),
      contact_name: "Ana Visitor",
      contact_email: "ana.visitor@example.com",
      message: "My card was charged twice.",
    };
    api(() => Response.json({ items: [visitor], next_cursor: null }));

    const page = await render();

    expect(page).toContain("Visitor");
    for (const text of ["Ana Visitor", "ana.visitor@example.com", "charged twice", "mailto:"]) {
      expect(page).not.toContain(text);
    }
  });

  it("speaks the staff member's language", async () => {
    api(() => Response.json({ items: [item({ topic: "safety" })], next_cursor: null }), "es");

    const page = await render();

    for (const text of ["Soporte", "Abiertos", "Cliente", "Seguridad", "Abierto"]) {
      expect(page).toContain(text);
    }
    expect(page).not.toContain("Open");
  });

  it("asks nothing of the API without a staff session", async () => {
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => me("customer") }));

    await expect(render()).rejects.toBeInstanceOf(RedirectSignal);

    expect(requestsTo(fetchMock.mock.calls, TICKETS)).toEqual([]);
  });
});
