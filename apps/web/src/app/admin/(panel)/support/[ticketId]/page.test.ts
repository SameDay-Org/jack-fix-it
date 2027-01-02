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
  inbound,
  INBOUND_ID,
  JOB_ID,
  me,
  reply,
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
    const buttons = (page.match(/<button[^>]*>/g) ?? []).filter((button) =>
      button.includes("aria-pressed"),
    );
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

  it.each([
    [["support_chat"], false],
    [["manage_requests", "support_chat"], true],
    // Read a moment after the list was: the ticket is what the API let them read.
    [[], false],
  ])("with %j, the request's code is a link: %s (#726)", async (permissions, link) => {
    const id = "5e9d0c1b-1111-4222-8333-944455556666";
    fetchMock.mockImplementation(
      routeFetch({
        "/v1/auth/me": () => me("agent"),
        "/v1/admin/me": () => Response.json({ id, role: "agent", permissions }),
        [TICKET]: () =>
          Response.json(ticket({ job_request_id: id, job_request_code: "JF-000102" })),
      }),
    );
    const page = decoded(await markup());
    expect(page).toContain("JF-000102");
    expect(page.includes(`href="/admin/requests/${id}"`)).toBe(link);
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
      new RegExp(`class="([^"]*)"[^>]*>(?:<span class="leading-[^"]*">)?${text}<`)
        .exec(page)?.[1]
        .split(" ") ?? [];

    // A flex item does not shrink below its longest word unless it may break anywhere.
    expect(classes(name)).toEqual(expect.arrayContaining(["min-w-0", "wrap-anywhere"]));
    expect(classes("Visitor")).toContain("shrink-0");
    expect(classes(email)).toContain("break-all");
  });

  it.each([
    ["a link", "rosa"],
    ["plain text, with nothing before its @", ""],
  ])("cuts a visitor's email off the line on it, its letters whole: %s", async (_, name) => {
    // The public form takes accents after the @, stacked too: they would cross that nobody
    // verified the address, right under it. It takes any script as well, and letters that reach out
    // of the panel's line (Burmese ones 3 px, Javanese ones 11) stay whole.
    const email = `${name}@e${"\u0333".repeat(40)}xample.com`;
    api(() => Response.json(visitorTicket({ contact_email: email })));

    const [, holder, around, box, letters, line] =
      new RegExp(
        `<(a|dd) [^>]*class="([^"]*)"[^>]*><span class="([^"]*)"><span class="([^"]*)">${email}</span></span>(?:</a>)?<span class="([^"]*)">Address typed by the visitor, not verified\\.<`,
      )
        .exec(await markup())
        ?.map((classes) => classes.split(" ")) ?? [];

    expect(holder).toEqual([name === "" ? "dd" : "a"]);
    // An inline box would cut nothing. Its margin takes back the room that it has on every side: these
    // classes and no other, since a "py-0" more would cut the feet of those letters again.
    expect(box).toEqual(["-m-1", "overflow-hidden", "p-1", "block", "break-all"]);
    // Its lines are as high as the font of its script asks for,
    expect(letters).toEqual(["leading-[normal]"]);
    // and the panel's line begins where that room ends.
    expect(line).toEqual(expect.arrayContaining(["block", "mt-1"]));
    // The room is not the link's, whose focus ring would be drawn over that line, and nothing around
    // the box cuts it.
    expect(around?.includes("flow-root")).toBe(name !== "");
    expect(around?.join(" ")).not.toContain("overflow");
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

    for (const text of [
      "Pago",
      "Sin nombre registrado",
      "Conversación",
      "Tu respuesta",
      "Enviar respuesta",
      "Se envía por correo al correo de la cuenta.",
      "Todos los tickets",
    ]) {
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

/** The entries of the conversation, in the order of the page: who wrote each, and its text. */
function entries(page: string): string[] {
  const list =
    /<ol aria-labelledby="ticket-conversation"[^>]*>([\s\S]*?)<\/ol>/.exec(page)?.[1] ?? "";
  return [...list.matchAll(/<li aria-labelledby="([^"]+)"[^>]*>([\s\S]*?)<\/li>/g)].map(
    ([, label, entry]) =>
      `${label}: ${entry
        .replace(/<[^>]+>/g, " ")
        .replace(/\s+/g, " ")
        .trim()}`,
  );
}

describe("support ticket page: the conversation and the reply (#776)", () => {
  const OTHER = "1b2c3d4e-1111-4222-8333-944455556666";

  it("lists the person's message first, then each reply, oldest first, each named by who wrote it", async () => {
    api(() =>
      Response.json(
        ticket({
          status: "in_progress",
          replies: [
            reply(),
            reply({
              id: OTHER,
              body: "Any news?",
              staff_first_name: null,
              created_at: "2026-11-08T09:00:00Z",
            }),
          ],
        }),
      ),
    );

    const html = await markup();
    const page = decoded(html);

    expect(page).toMatch(/<h2 [^>]*id="ticket-conversation"[^>]*>Conversation<\/h2>/);
    const [message, first, second, ...more] = entries(html);
    expect(more).toEqual([]);
    expect(message).toMatch(/^ticket-message: Ana Nov 7, 2026, 2:30 PM UTC The app froze/);
    // A staff member's first name, or "Staff" when there is none to show; each marked Team.
    expect(first).toBe(
      "reply-9a8b7c6d-1111-4222-8333-944455556666: Sam Team Nov 7, 2026, 3:00 PM UTC We fixed it. Try the payment again. Sent by email",
    );
    expect(second).toBe(
      `reply-${OTHER}: Staff Team Nov 8, 2026, 9:00 AM UTC Any news? Sent by email`,
    );
    // The label each entry points at exists, once.
    for (const id of ["ticket-message", `reply-${OTHER}`]) {
      expect(html.split(`id="${id}"`)).toHaveLength(2);
    }
    // The message is on the page once: in the conversation, as it was typed.
    expect(page.split("The app froze on the payment step.")).toHaveLength(2);
    expect(html).toMatch(
      /<p class="[^"]*\bwhitespace-pre-wrap\b[^"]*">We fixed it\.\nTry the payment again\.<\/p>/,
    );
  });

  it("draws a reply that looks like HTML as text, and so its writer's name", async () => {
    api(() =>
      Response.json(
        ticket({
          replies: [
            reply({
              body: '<img src=x onerror="alert(1)"><b>bold</b> & more',
              staff_first_name: '<i onmouseover="x()">Sam</i>',
            }),
          ],
        }),
      ),
    );

    const html = await markup();

    expect(html).not.toContain("<img");
    expect(html).not.toContain("<b>bold</b>");
    expect(html).not.toContain("<i onmouseover");
    expect(html).toContain(
      "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;&lt;b&gt;bold&lt;/b&gt; &amp; more",
    );
    expect(html).toContain("&lt;i onmouseover=&quot;x()&quot;&gt;Sam&lt;/i&gt;");
  });

  it("says what became of each reply's email, and offers Try again only where it can work", async () => {
    const ids = ["sent", "failed", "sending", "unconfirmed"] as const;
    api(() =>
      Response.json(
        ticket({
          replies: ids.map((email_status, at) =>
            reply({ id: `${at}b2c3d4e-1111-4222-8333-944455556666`, email_status }),
          ),
        }),
      ),
    );

    const html = await markup();
    const [, sent, failed, sending, unconfirmed] = entries(html);

    expect(sent).toMatch(/Sent by email$/);
    expect(failed).toMatch(/Not delivered Try again$/);
    expect(sending).toMatch(/Being sent\. Reload in a few minutes to see how it went\.$/);
    expect(unconfirmed).toMatch(
      /Delivery not confirmed: it may have arrived\. If the person did not get it, write a new reply\.$/,
    );
    // One button that tries again, on the reply that was refused; none that could not work.
    expect(decoded(html).split(">Try again</button>")).toHaveLength(2);
    for (const entry of [sent, sending, unconfirmed]) expect(entry).not.toContain("Try again");
  });

  it("shows the form that answers: a text of 2000 at most, where it goes, and a button that is never disabled", async () => {
    api(() => Response.json(ticket()));

    const html = await markup();
    const page = decoded(html);

    const field = /<textarea[^>]*>/.exec(html)?.[0] ?? "";
    for (const part of ['name="body"', 'maxLength="2000"', "required", 'rows="2"']) {
      expect(field).toContain(part);
    }
    expect(field).toContain("field-sizing-content");
    expect(page).toMatch(/<label[^>]*>Your reply<\/label>/);
    expect(page).toMatch(/0 \/ 2000\s*<span class="sr-only"> characters<\/span>/);
    // An account's own email: said, never printed, and nothing to verify.
    expect(page).toContain("Sent by email to the account's email.");
    expect(page).not.toContain("not verified");
    expect(page).not.toContain("@");
    const send = /<button[^>]*>Send reply<\/button>/.exec(page)?.[0] ?? "";
    expect(send).toContain('type="submit"');
    expect(send).toContain('aria-disabled="true"'); // blank
    expect(send).not.toContain('disabled=""');
    // The nonce the reply's key is made from: a UUID, new with each page.
    const nonce = /<input type="hidden" name="nonce" value="([^"]+)"/.exec(html)?.[1] ?? "";
    expect(nonce).toMatch(/^[0-9a-f-]{36}$/);
    expect(/<input type="hidden" name="nonce" value="([^"]+)"/.exec(await markup())?.[1]).not.toBe(
      nonce,
    );
    expect(page).not.toContain("This ticket is closed");
  });

  it("says a visitor's address was typed by them and verified by nobody, by the address and by the form", async () => {
    api(() =>
      Response.json(
        ticket({
          role: "visitor",
          user_id: null,
          user_first_name: null,
          contact_name: "Rosa",
          contact_email: "rosa@example.com",
        }),
      ),
    );

    const page = await render();

    expect(page.split("Address typed by the visitor, not verified.")).toHaveLength(3);
    // As it reads, and as a screen reader says it of the field and the button: the box round the
    // address (#924) adds and takes away nothing.
    expect(page.replaceAll(/<[^>]*>/g, "")).toContain(
      "Sent by email to rosa@example.com. Address typed by the visitor, not verified.",
    );
    expect(entries(page)[0]).toMatch(/^ticket-message: Rosa /);
  });

  it("keeps the form on a closed ticket, with a note that replying keeps it closed", async () => {
    api(() => Response.json(ticket({ status: "closed", closed_at: "2026-11-09T10:00:00Z" })));

    const page = await render();

    expect(page).toContain("This ticket is closed; replying keeps it closed.");
    expect(page).toContain("<textarea");
    expect(pressed(page)).toEqual({ Open: "false", "In progress": "false", Closed: "true" });
  });

  it("has no form for a deleted account's ticket, and says why", async () => {
    api(() =>
      Response.json(
        ticket({
          user_deleted: true,
          user_first_name: null,
          replies: [reply({ email_status: "failed" })],
        }),
      ),
    );

    const page = await render();

    expect(page).toContain(
      "This person deleted their account: there is no address left to answer.",
    );
    expect(page).not.toContain("<textarea");
    expect(page).not.toContain("Send reply");
    // The thread stays readable, and a reply that was not delivered says so with no button:
    // a new try has nowhere to go.
    expect(entries(page)).toHaveLength(2);
    expect(entries(page)[1]).toMatch(/Not delivered$/);
    expect(page).not.toContain("Try again");
  });

  it("has no form for a visitor's ticket with no address", async () => {
    api(() =>
      Response.json(
        ticket({ role: "visitor", user_id: null, contact_name: "Rosa", contact_email: null }),
      ),
    );

    const page = await render();

    expect(page).toContain("This ticket has no address to answer.");
    expect(page).not.toContain("<textarea");
  });

  it("lets a 2000-character reply with no space and an 80-character name wrap", async () => {
    api(() =>
      Response.json(
        ticket({
          role: "visitor",
          user_id: null,
          contact_name: "N".repeat(80),
          contact_email: "rosa@example.com",
          replies: [reply({ body: "x".repeat(2000), staff_first_name: "S".repeat(60) })],
        }),
      ),
    );

    const html = await markup();

    expect(html).toMatch(new RegExp(`<p class="[^"]*\\bwrap-anywhere\\b[^"]*">x{2000}</p>`));
    // The name is on the page twice (the card, the conversation) and wraps in both.
    expect(
      html.match(
        new RegExp(
          `<span class="[^"]*\\bmin-w-0\\b[^"]*\\bwrap-anywhere\\b[^"]*"><span [^>]*>N{80}</span></span>`,
          "g",
        ),
      ),
    ).toHaveLength(2);
    expect(html).toMatch(new RegExp(`<span class="[^"]*\\bwrap-anywhere\\b[^"]*">S{60}</span>`));
  });
});

describe("support ticket page: the answers that came by email (#878)", () => {
  const LATER = "5e6f7a8b-1111-4222-8333-944455556666";
  const NOTE = {
    en: "Quoted text and signatures are left out when they can be recognized. The support mailbox keeps the whole email for 30 days.",
    es: "El texto citado y las firmas se omiten cuando se pueden reconocer. El buzón de soporte guarda el correo completo durante 30 días.",
  };

  it("lists them among the team's replies, by the time each reached the ticket", async () => {
    const second = "1b2c3d4e-1111-4222-8333-944455556666";
    const third = "3a4b5c6d-1111-4222-8333-944455556666";
    api(() =>
      Response.json(
        ticket({
          replies: [
            reply({ created_at: "2026-11-07T15:00:00Z" }),
            reply({ id: second, body: "Any news?", created_at: "2026-11-07T17:00:00Z" }),
          ],
          inbound_messages: [
            // Half a second after a reply: as text, this time sorts before that one.
            inbound({ created_at: "2026-11-07T15:00:00.500000Z" }),
            // At the very instant of a reply: who was last is not known, and the ticket needs one.
            inbound({ id: LATER, body: "And the refund?", created_at: "2026-11-07T17:00:00Z" }),
            // Nor between these two: they keep the order that the API gave them.
            inbound({ id: third, body: "Hello?", created_at: "2026-11-07T17:00:00Z" }),
          ],
        }),
      ),
    );

    const order = entries(await markup()).map((entry) => entry.split(":")[0]);

    expect(order).toEqual([
      "ticket-message",
      "reply-9a8b7c6d-1111-4222-8333-944455556666",
      `inbound-${INBOUND_ID}`,
      `reply-${second}`,
      `inbound-${LATER}`,
      `inbound-${third}`,
    ]);
  });

  // The seconds are as the API writes them: with six digits after the point, or none when all are
  // zero. The last entry is whoever its `needs_reply` goes by, and it compares every digit (#921).
  it.each([
    ["the reply, within a millisecond", "02.345100Z", "02.345900Z", "reply"],
    ["the email, within a millisecond", "02.345900Z", "02.345100Z", "email"],
    ["the reply, by one microsecond", "02.345678Z", "02.345679Z", "reply"],
    ["the email, by one microsecond", "02.345679Z", "02.345678Z", "email"],
    ["the reply, one microsecond past a whole second", "02Z", "02.000001Z", "reply"],
    ["the email, one microsecond past a whole second", "02.000001Z", "02Z", "email"],
    ["the reply, over the edge of a millisecond", "02.345999Z", "02.346000Z", "reply"],
    ["the email, when both came at the same instant", "02.345500Z", "02.345500Z", "email"],
  ] as const)("puts last who wrote last: %s", async (_, emailed, replied, last) => {
    const at = (seconds: string) => `2026-11-07T16:10:${seconds}`;
    api(() =>
      Response.json(
        ticket({
          replies: [reply(), reply({ id: LATER, created_at: at(replied) })],
          inbound_messages: [inbound({ created_at: at(emailed) })],
        }),
      ),
    );

    const order = entries(await markup()).map((entry) => entry.split(":")[0]);

    const [email, answer] = [`inbound-${INBOUND_ID}`, `reply-${LATER}`];
    expect(order.slice(2)).toEqual(last === "reply" ? [email, answer] : [answer, email]);
  });

  it.each([
    [
      "en",
      "Email received Nov 7, 2026, 4:10 PM UTC From (as the email says): ana@example.com Not verified It works now. Thank you!",
      "Reached this ticket: Nov 8, 2026, 9:00 AM UTC",
    ],
    [
      "es",
      "Correo recibido 7 nov 2026, 16:10 UTC De (según el correo): ana@example.com Sin verificar It works now. Thank you!",
      "Llegó a este ticket: 8 nov 2026, 9:00 UTC",
    ],
  ] as const)(
    "says when each came and from what address, which nobody verified, and names no author (%s)",
    async (locale, said, reached) => {
      // Stored the next day: first is when it was received, and a line says when it reached the ticket,
      // where it stands (#922).
      const late = inbound({ created_at: "2026-11-08T09:00:00Z" });
      api(() => Response.json(ticket({ inbound_messages: [late] })), locale);

      const html = await markup();
      const [, answer, ...more] = entries(html);

      expect(more).toEqual([]);
      expect(answer?.replaceAll(/[\u00a0\u202f]/g, " ")).toBe(
        `inbound-${INBOUND_ID}: ${said} ${reached} ${NOTE[locale]}`,
      );
      expect(answer).not.toContain("Ana");
      expect(html.split(`id="inbound-${INBOUND_ID}"`)).toHaveLength(2);
      // The address stands apart from the words around it, whatever way its letters run.
      expect(html).toMatch(/<bdi [^>]*><span [^>]*>ana@example\.com<\/span><\/bdi>/);
    },
  );

  // It counts every digit that the API gives, as the order of the entries does: a Date drops the last
  // three, and an email a microsecond over the minute would say nothing.
  it.each([
    ["seconds after it", "10:00.345678Z", "10:02.345678Z", false],
    ["a microsecond less than a minute after it", "10:00.345679Z", "11:00.345678Z", false],
    ["a minute after it", "10:00Z", "11:00Z", false],
    ["a minute after it, to the microsecond", "10:00.345678Z", "11:00.345678Z", false],
    ["a minute and a microsecond after it", "10:00.345678Z", "11:00.345679Z", true],
    ["the same, from a whole second", "10:00Z", "11:00.000001Z", true],
    ["the same, to a whole second", "10:00.999999Z", "11:01Z", true],
    ["61 seconds after it", "10:00Z", "11:01Z", true],
  ])(
    "says when an email reached the ticket only if that was late: %s (#922)",
    async (_, received, reached, says) => {
      const [received_at, created_at] = [`2026-11-07T16:${received}`, `2026-11-07T16:${reached}`];
      api(() =>
        Response.json(ticket({ inbound_messages: [inbound({ received_at, created_at })] })),
      );

      const [, answer] = entries(await markup());

      expect(answer?.includes("Reached this ticket")).toBe(says);
    },
  );

  it("says so of one with files alone too, in the reader's own time and outside its box", async () => {
    const created_at = "2026-11-08T09:00:00Z";
    // On a first page the server writes UTC, and the browser puts the reader's own time there. That
    // may be longer ("GMT-3"): on a phone it has a line to itself, or the note under it would move down
    // as the browser takes over.
    const line = new RegExp(
      `<p class="flex flex-col text-xs text-gray-500 md:block">Reached this ticket: <time [^>]*"${created_at}"`,
    );

    const { html, quoted } = await told({ created_at });
    const files = await told({ created_at, body: null, attachment_count: 2 });

    expect(html).toMatch(line);
    expect(quoted).toEqual(["It works now.\nThank you!"]);
    expect(files.html).toMatch(line);
  });

  it("draws what a stranger wrote as text, with no markup and no link", async () => {
    const body =
      '<img src=x onerror="alert(1)"> **now** [here](https://evil.example/a)\nhttps://evil.example/b me@evil.example 305-555-0142';
    api(() =>
      Response.json(
        ticket({
          inbound_messages: [inbound({ body, sender_email: "<b>me</b>@evil.example" })],
        }),
      ),
    );

    const html = await markup();

    expect(html).not.toMatch(/<img|<b>/);
    expect(decoded(html)).toContain(`>${body}</blockquote>`);
    expect(html).toContain("&lt;b&gt;me&lt;/b&gt;@evil.example");
    // Its line breaks are kept by the style, and every link of the page is a page of the panel.
    expect(html).toMatch(/<blockquote [^>]*\bwhitespace-pre-wrap\b[^>]*>&lt;img/);
    for (const [, href] of html.matchAll(/<a [^>]*href="([^"]*)"/g))
      expect(href).toMatch(/^\/admin/);
  });

  it("keeps a stranger's accents off everything around them", async () => {
    // Stacked on one letter, they are drawn far above and below its line: over the label that says
    // that nobody verified the address, and over the team's reply. Each text has a box of its own
    // that cuts them: in one shared with a word of the panel's, they would cross that word (#921).
    const accents = "\u0333\u0305".repeat(35);
    const cut = '(?:[^" ]+ )*overflow-hidden(?: [^" ]+)*';
    // With room for whole letters: these classes and no other, which could take that room away.
    const boxed = (own: string) =>
      `class="-m-1 overflow-hidden p-1 ${own}"><span class="leading-\\[normal\\]">`;
    // In a row each is a box; as words among words it would be none, and cut nothing. The gaps keep
    // the panel's words out of that room, 4 px, on that line and on the next.
    const row = 'class="(?:[^" ]+ )*flex (?:[^" ]+ )*gap-(?:2|x-2 gap-y-1)(?: [^" ]+)*"';
    const rowAbove = `<div class="flex flex-col gap-1"><p id="inbound-[^>]*>(?:(?!</p>).)*</p>`;
    const answer = inbound({ body: `N${accents}o`, sender_email: `a${accents}na@example.com` });
    const visitor = { role: "visitor", user_id: null, contact_email: "rosa@example.com" } as const;
    api(() =>
      Response.json(
        ticket({ ...visitor, contact_name: `R${accents}osa`, inbound_messages: [answer] }),
      ),
    );

    const html = await markup();

    expect(html).toMatch(new RegExp(`<blockquote [^>]*class="${cut}">N${accents}o</blockquote>`));
    expect(html).toMatch(
      new RegExp(
        `${rowAbove}<p ${row}>From \\(as the email says\\):<bdi ${boxed("min-w-0 wrap-anywhere")}a${accents}na@example\\.com</span></bdi><span [^>]*>Not verified</span></p>`,
      ),
    );
    // The name, in the card and in the thread, and the message are a stranger's too.
    const name = new RegExp(
      `<(p|dd)[^>]* ${row}><span ${boxed("min-w-0 font-semibold wrap-anywhere")}R${accents}osa</span></span>`,
      "g",
    );
    expect([...html.matchAll(name)].map(([, tag]) => tag)).toEqual(["dd", "p"]);
    expect(html).toMatch(new RegExp(`<p class="${cut}">The app froze`));
  });

  it.each([
    ["en", "Sent by email to ", " Address typed by the visitor, not verified."],
    ["es", "Se envía por correo a ", " Dirección escrita por el visitante, sin verificar."],
  ] as const)(
    "keeps a visitor's accents off the sentence that says where a reply goes (%s)",
    async (locale, before, after) => {
      // The public form takes accents after the @, and U+11363 is drawn sideways, over what follows on
      // the line (#924).
      const email = `rosa@e${"\u{11363}\u0333".repeat(20)}xample.com`;
      const visitor = { role: "visitor", user_id: null, contact_email: email } as const;
      api(() => Response.json(ticket(visitor)), locale);

      const hint = /<p id="[^"]*-to" class="([^"]*)">(.*?)<\/p>/.exec(await markup());

      // A long address wraps in its box, which has that from the sentence.
      expect(hint?.[1]).toBe("min-w-0 wrap-anywhere");
      // The box cuts them, and holds no word of the panel's. The spaces beside it are the sentence's:
      // it takes its room from them, and a screen reader hears the words apart.
      expect(hint?.[2]).toBe(
        `${before}<span class="-mx-0.5 inline-flex max-w-full overflow-hidden px-0.5 py-1 leading-[normal]">${email}.</span>${after}`,
      );
    },
  );

  it("draws the edge of what a stranger wrote, and says that it is quoted", async () => {
    api(() => Response.json(ticket({ inbound_messages: [inbound()] })));

    // Its fill is faint, and gone in a contrast theme: the border stays. A paragraph would be read
    // out as one more of the panel's own. Its first letters say which way it runs.
    expect(await markup()).toMatch(
      /<blockquote dir="auto" class="[^"]*\bborder border-gray-500\/30\b[^"]*">It works now/,
    );
  });

  /** The answer's entry after its address and the label by it: its text, and what the panel says. */
  async function told(extra: Parameters<typeof inbound>[0], locale: "en" | "es" = "en") {
    api(() => Response.json(ticket({ inbound_messages: [inbound(extra)] })), locale);
    const html = await markup();
    const entry = entries(html)[1] ?? "";
    const label = locale === "en" ? "Not verified " : "Sin verificar ";
    const quoted = [...html.matchAll(/<blockquote [^>]*>([^<]*)<\/blockquote>/g)];
    return {
      html,
      said: entry.slice(entry.indexOf(label) + label.length),
      /** What is in the boxes of the answers: a stranger's words, and never the panel's. */
      quoted: quoted.map(([, words]) => words),
    };
  }

  it.each([
    ["en", 1, "It works now. Thank you! 1 file came with this email. It isn't shown here."],
    ["en", 12, "It works now. Thank you! 12 files came with this email. They aren't shown here."],
    ["es", 1, "It works now. Thank you! Este correo llegó con 1 archivo. No se muestra aquí."],
    ["es", 12, "It works now. Thank you! Este correo llegó con 12 archivos. No se muestran aquí."],
  ] as const)("says how many files came with one (%s, %i)", async (locale, count, said) => {
    const answer = await told({ attachment_count: count }, locale);
    expect(answer.said.replaceAll("&#x27;", "'")).toBe(`${said} ${NOTE[locale]}`);
    expect(answer.quoted).toEqual(["It works now.\nThank you!"]);
  });

  it.each([
    [
      "en",
      "No new text found in this email. 2 files came with this email. They aren't shown here.",
    ],
    [
      "es",
      "No se encontró texto nuevo en este correo. Este correo llegó con 2 archivos. No se muestran aquí.",
    ],
  ] as const)(
    "says that no new text was found in one that came with files alone, and never draws it as theirs (%s)",
    async (locale, words) => {
      const { html, said, quoted } = await told({ body: null, attachment_count: 2 }, locale);

      expect(said.replaceAll("&#x27;", "'")).toBe(`${words} ${NOTE[locale]}`);
      // The box holds what the person wrote and nothing else: here there is none but the message's.
      expect(quoted).toEqual([]);
      expect(html.match(/\bwhitespace-pre-wrap\b/g)).toHaveLength(1);
    },
  );

  it.each([
    ["en", "The text was cut: the email was longer."],
    ["es", "El texto se cortó: el correo era más largo."],
  ] as const)("says that a text was cut, under it (%s)", async (locale, cut) => {
    const { said, quoted } = await told({ truncated: true }, locale);
    expect(said).toBe(`It works now. Thank you! ${cut} ${NOTE[locale]}`);
    expect(quoted).toEqual(["It works now.\nThank you!"]);
  });

  // #916: only a part of an email is read. When nothing shows in that part, the answer may be in
  // the rest: the api gives no text, and says that it was cut, with files or without.
  it.each([
    ["en", 0, "No new text found in this email. The text was cut: the email was longer."],
    [
      "en",
      1,
      "No new text found in this email. The text was cut: the email was longer. 1 file came with this email. It isn't shown here.",
    ],
    [
      "es",
      0,
      "No se encontró texto nuevo en este correo. El texto se cortó: el correo era más largo.",
    ],
  ] as const)(
    "says both of one that was cut before any text in it showed (%s, %i files)",
    async (locale, count, words) => {
      const email = { body: null, truncated: true, attachment_count: count };

      const { said, quoted } = await told(email, locale);

      expect(said.replaceAll("&#x27;", "'")).toBe(`${words} ${NOTE[locale]}`);
      expect(quoted).toEqual([]);
    },
  );

  it("lets a longest address and a 10,000-character text with no space wrap", async () => {
    const email = `${"a".repeat(64)}@${"b".repeat(63)}.${"c".repeat(63)}.${"d".repeat(57)}.com`;
    expect(email).toHaveLength(254);

    const { html } = await told({ sender_email: email, body: "x".repeat(10_000) });

    expect(html).toMatch(/<blockquote [^>]*\bwrap-anywhere\b[^>]*>x{10000}<\/blockquote>/);
    expect(html).toMatch(
      new RegExp(
        `<bdi class="[^"]*\\bmin-w-0\\b[^"]*\\bwrap-anywhere\\b[^"]*"><span [^>]*>${email}</span></bdi>`,
      ),
    );
  });
});
