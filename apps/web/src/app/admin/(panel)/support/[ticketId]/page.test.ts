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
    // A missing record answers 404 (not-found.tsx, #494).
    notFound: () => {
      throw new Error("NEXT_NOT_FOUND");
    },
  };
});
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import {
  ACCESS_TOKEN,
  decoded,
  JOB_ID,
  me,
  requestsTo,
  signIn,
  ticket,
  TICKET_ID,
} from "../support-test-helpers";
import TicketPage from "./page";

const TICKET = `/v1/admin/support/tickets/${TICKET_ID}`;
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

function api(one: () => Response, locale = "en"): void {
  fetchMock.mockImplementation(
    routeFetch({ "/v1/auth/me": () => me("admin", locale), [TICKET]: one }),
  );
}

async function markup(ticketId = TICKET_ID): Promise<string> {
  return renderToStaticMarkup(await TicketPage({ params: Promise.resolve({ ticketId }) }));
}

async function render(ticketId = TICKET_ID): Promise<string> {
  return decoded(await markup(ticketId));
}

function pressed(page: string): Record<string, string | undefined> {
  const buttons = page.matchAll(/<button[^>]*aria-pressed="(true|false)"[^>]*>([^<]*)<\/button>/g);
  return Object.fromEntries([...buttons].map(([, value, label]) => [label, value]));
}

describe("support ticket page", () => {
  it("shows the ticket with its message as typed and the status control", async () => {
    api(() =>
      Response.json(
        ticket({
          topic: "safety",
          role: "pro",
          job_id: JOB_ID,
          job_request_id: "5e9d0c1b-1111-4222-8333-944455556666",
          job_request_code: "JF-000102",
          app_version: "9.8.7 (654)",
          platform: "ios",
          status: "in_progress",
        }),
      ),
    );

    const html = await markup();
    const page = decoded(html);

    const [request] = requestsTo(fetchMock.mock.calls, TICKET);
    expect(new Headers(request?.init?.headers).get("Authorization")).toBe(`Bearer ${ACCESS_TOKEN}`);
    // The job by its request code, a link to the card of its request (#503); never its raw id.
    expect(page).toMatch(
      /<a [^>]*href="\/admin\/requests\/5e9d0c1b-1111-4222-8333-944455556666"[^>]*>JF-000102<\/a>/,
    );
    expect(page).not.toContain(JOB_ID);
    for (const text of ["Safety", "Ana", "Pro", "9.8.7 (654) · iOS", "All tickets"]) {
      expect(page).toContain(text);
    }
    // The text is shown as text, line breaks kept by the style: markup in it stays inert.
    expect(page).toContain(
      "The app froze on the payment step.\nCall me at 305-555-0142 <b>please</b>.",
    );
    expect(html).toContain("&lt;b&gt;please&lt;/b&gt;");
    expect(page).toContain("whitespace-pre-wrap");
    // A readable width once the page is wide (max-w-prose from 1280 px).
    expect(html).toMatch(
      /<p class="[^"]*\bxl:max-w-prose\b[^"]*">The app froze on the payment step/,
    );
    expect(pressed(page)).toEqual({ Open: "false", "In progress": "true", Closed: "false" });
    // No button is disabled (the focus never lands on a dead control): the pressed one
    // submits nothing, the others submit their status.
    const buttons = page.match(/<button[^>]*>/g) ?? [];
    expect(buttons).toHaveLength(3);
    for (const button of buttons) {
      expect(button).not.toContain('disabled=""');
      const type = button.includes('aria-pressed="true"') ? 'type="button"' : 'type="submit"';
      expect(button).toContain(type);
    }
    expect(page).toContain('role="status"');
    expect(page).toContain("Nov 7, 2026, 2:30 PM UTC");
    expect(page).not.toContain(ACCESS_TOKEN);
  });

  it("shows no job row when the API names no request for it (#503)", async () => {
    api(() =>
      Response.json(ticket({ job_id: JOB_ID, job_request_id: null, job_request_code: null })),
    );

    const page = decoded(await markup());

    expect(page).not.toContain(">Job<");
    expect(page).not.toContain(JOB_ID);
    expect(page).not.toContain("/admin/requests/");
  });

  it("shows when a closed ticket was closed", async () => {
    api(() => Response.json(ticket({ status: "closed", closed_at: "2026-11-08T09:05:00Z" })));

    const page = await render();

    expect(page).toContain("Nov 8, 2026, 9:05 AM UTC");
    expect(pressed(page)).toEqual({ Open: "false", "In progress": "false", Closed: "true" });
  });

  it("answers 404 when the ticket does not exist (#494)", async () => {
    api(() => Response.json({ error: { code: "ticket_not_found" } }, { status: 404 }));

    await expect(render()).rejects.toThrow("NEXT_NOT_FOUND");
  });

  it.each(["not-a-uuid", "..", "%2e%2e", `${TICKET_ID}/../..`])(
    "never asks the API for an id that is not a UUID (%s)",
    async (ticketId) => {
      fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => me("agent") }));

      await expect(render(ticketId)).rejects.toThrow("NEXT_NOT_FOUND");
      expect(fetchMock.mock.calls.map(([input]) => new URL(String(input)).pathname)).toEqual([
        "/v1/auth/me",
      ]);
    },
  );

  it("shows the error state when the API fails", async () => {
    api(() => Response.json({ error: { code: "internal_error" } }, { status: 500 }));

    const page = await render();

    expect(page).toContain('role="alert"');
    expect(page).toContain("We couldn't load this ticket. Try again in a moment.");
    expect(page).not.toContain("<button");
  });

  it("says Deleted user for a deleted account's ticket (#97)", async () => {
    api(() => Response.json(ticket({ user_first_name: null, user_deleted: true })));
    const page = await render();
    expect(page).toContain("Deleted user");
    expect(page).not.toContain("No name on file");
  });

  /** A visitor's ticket from the public form (#643): no account, the contact they gave. */
  const visitorTicket = (extra: Parameters<typeof ticket>[0] = {}) =>
    ticket({
      user_id: null,
      user_first_name: null,
      role: "visitor",
      contact_name: "Ana Visitor",
      contact_email: "ana.visitor+1@example.com",
      ...extra,
    });

  /** The href of every link that is not a page of the panel. */
  const outsideLinks = (page: string) =>
    [...page.matchAll(/<a [^>]*href="([^"]+)"/g)]
      .map(([, href]) => href ?? "")
      .filter((href) => !href.startsWith("/"));

  it.each([
    ["en", "From", "Email", "Visitor"],
    ["es", "De", "Correo", "Visitante"],
  ] as const)(
    "names a visitor's contact, with an email link and no phone (%s, #710)",
    async (locale, from, email, role) => {
      api(() => Response.json(visitorTicket()), locale);

      const page = await render();
      const text = page.replaceAll(/<[^>]+>/g, " ").replaceAll(/\s+/g, " ");

      expect(text).toContain(`${from} Ana Visitor ${role}`);
      expect(text).toContain(`${email} ana.visitor+1@example.com`);
      expect(outsideLinks(page)).toEqual(["mailto:ana.visitor%2B1@example.com"]);
      expect(page).not.toMatch(/href="(tel|sms):/);
      expect(text).not.toContain("No name on file");
      expect(text).not.toContain("Sin nombre registrado");
    },
  );

  it("shows a visitor's name and email as text: markup stays inert (#710)", async () => {
    api(() =>
      Response.json(
        visitorTicket({ contact_name: "<b>Ana</b>", contact_email: "a<i>x</i>@example.com" }),
      ),
    );

    const html = await markup();

    expect(html).toContain("&lt;b&gt;Ana&lt;/b&gt;");
    expect(html).not.toContain("<b>Ana</b>");
    expect(html).not.toContain("<i>x</i>");
  });

  it("lets a longest unbroken name and email wrap instead of widening the page (#743)", async () => {
    // The longest the form allows, with no space: 80 characters of name, a 254-character email.
    const name = "A".repeat(80);
    const email = `${"a".repeat(64)}@${"b".repeat(63)}.${"c".repeat(63)}.${"d".repeat(57)}.com`;
    expect(email).toHaveLength(254);
    api(() => Response.json(visitorTicket({ contact_name: name, contact_email: email })));

    const page = await render();
    const classes = (text: string) =>
      new RegExp(`class="([^"]*)"[^>]*>${text}<`).exec(page)?.[1].split(" ") ?? [];

    // A flex item does not shrink below its longest word unless it may break anywhere.
    expect(classes(name)).toEqual(expect.arrayContaining(["min-w-0", "wrap-anywhere"]));
    expect(classes("Visitor")).toContain("shrink-0");
    expect(classes(email)).toContain("break-all");
  });

  it("names no contact on a customer's ticket, even if the API sent one (#710)", async () => {
    api(() =>
      Response.json(ticket({ contact_name: "Someone Else", contact_email: "else@example.com" })),
    );

    const page = await render();

    expect(page).not.toContain("Someone Else");
    expect(page).not.toContain("else@example.com");
    expect(page).not.toContain("mailto:");
  });

  it("speaks the staff member's language", async () => {
    api(() => Response.json(ticket({ user_first_name: null })), "es");

    const page = await render();

    for (const text of ["Pago", "Sin nombre registrado", "Mensaje", "Todos los tickets"]) {
      expect(page).toContain(text);
    }
    expect(pressed(page)).toEqual({ Abierto: "true", "En curso": "false", Cerrado: "false" });
  });

  it("asks nothing of the API without a staff session", async () => {
    fetchMock.mockImplementation(routeFetch({ "/v1/auth/me": () => me("customer") }));

    await expect(render()).rejects.toBeInstanceOf(RedirectSignal);

    expect(requestsTo(fetchMock.mock.calls, TICKET)).toEqual([]);
  });
});
