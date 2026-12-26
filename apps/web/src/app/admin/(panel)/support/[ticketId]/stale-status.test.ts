// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ACCESS_COOKIE, REFRESH_COOKIE, SESSION_COOKIE } from "@/lib/session";
import { auth, bound, FakeCookieJar, MARKER, routeFetch, TOKENS, user } from "@/lib/test-helpers";

const { jar, revalidatePath } = vi.hoisted(() => ({
  jar: { current: null as unknown },
  revalidatePath: vi.fn<(path: string) => void>(),
}));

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
vi.mock("next/cache", () => ({ revalidatePath }));

import { me, reply, REPLY_ID, signIn, ticket, TICKET_ID } from "../support-test-helpers";
import type { Reply, Ticket } from "../tickets";
import TicketPage from "./page";

const TICKET = `/v1/admin/support/tickets/${TICKET_ID}`;
const REPLIES = `${TICKET}/replies`;
const RESEND = `${REPLIES}/${REPLY_ID}/resend`;
const NOT_DELIVERED = "The reply was saved, but its email was not delivered. See it above.";

const fetchMock = vi.fn<typeof fetch>();
let root: Root;
let container: HTMLDivElement;
/** The ticket's replies as the API holds them: the page reads them, the two POSTs change them. */
let stored: Reply[];

beforeEach(() => {
  const cookies = new FakeCookieJar();
  jar.current = cookies;
  signIn(cookies);
  vi.stubEnv("API_INTERNAL_URL", "http://api.test.invalid:8000");
  vi.stubEnv("API_TIMEOUT_MS", "1000");
  vi.stubEnv("REFRESH_TOKEN_TTL_SECONDS", "2592000");
  vi.stubGlobal("fetch", fetchMock);
  stored = [];
  const sent = (email_status: Reply["email_status"], status: number) => {
    stored = [reply({ body: "We fixed it.", email_status })];
    return Response.json({ ...stored[0], ticket_status: "in_progress" }, { status });
  };
  fetchMock.mockImplementation(
    routeFetch({
      "/v1/auth/me": () => me("agent"),
      [TICKET]: () => Response.json(ticket({ status: "in_progress", replies: stored })),
      // The provider refuses the reply's email, then takes it at the new try.
      [REPLIES]: () => sent("failed", 201),
      [RESEND]: () => sent("sent", 200),
    }),
  );
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  revalidatePath.mockReset();
});

/** The page as the server draws it from the API now: the first read, or one after an action. */
const read = async (ticketId = TICKET_ID) => {
  const page = await TicketPage({ params: Promise.resolve({ ticketId }) });
  await act(async () => root.render(page));
};
/** Lets an action run to its answer: its requests are promises of the test's own. */
async function until(done: () => boolean): Promise<void> {
  for (let turn = 0; turn < 50 && !done(); turn += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
  expect(done()).toBe(true);
}
const field = () => container.querySelector("textarea") as HTMLTextAreaElement;
const button = (name: string) =>
  [...container.querySelectorAll("button")].find((one) => one.textContent === name);
/** What the reply form says under its button. */
const said = () => field().form?.querySelector('[role="status"]')?.textContent;
/** What the thread says of the reply's email. */
const line = () => container.querySelector("ol")?.lastElementChild?.textContent ?? "";
const reread = () => revalidatePath.mock.calls.filter(([path]) => path.endsWith(TICKET_ID)).length;

describe("the reply form's line and the thread (#862, B1)", () => {
  it("stops saying a reply's email was not delivered once Try again delivered it", async () => {
    await read();
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(
        field(),
        "We fixed it.",
      );
      field().dispatchEvent(new Event("input", { bubbles: true }));
    });

    // The reply is stored and its email refused: the form says so, and the page reads again.
    await act(async () => button("Send reply")?.click());
    await until(() => reread() === 1);
    await read();
    expect(said()).toBe(NOT_DELIVERED);
    expect(line()).toContain("Not delivered");

    // Try again delivers it, and the page reads the ticket again.
    await act(async () => button("Try again")?.click());
    await until(() => reread() === 2);
    await read();

    // The thread says it went out; the form no longer says the opposite beside its button.
    expect(line()).toContain("Sent by email");
    expect(line()).not.toContain("Not delivered");
    expect(said()).toBe("");
    expect(container.textContent).not.toContain("was not delivered");
    expect(button("Try again")).toBeUndefined();
    // One reply and one new try reached the API: nothing was written twice.
    const posts = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts.map(([input]) => new URL(String(input)).pathname)).toEqual([REPLIES, RESEND]);
  });
});

describe("a status that nobody knows was saved (#953)", () => {
  it.each([
    ["en", "We couldn't confirm it. Try again: if it went through, you'll see it here.", "Closed"],
    ["es", "No pudimos confirmarlo. Vuelve a intentarlo: si ya se hizo, lo verás aquí.", "Cerrado"],
  ] as const)(
    "says so, keeps the reply being written, and the same button settles it (%s)",
    async (locale, unconfirmed, closed) => {
      let status: "in_progress" | "closed" = "in_progress";
      let patches = 0;
      const routed = routeFetch({
        "/v1/auth/me": () => me("agent", locale),
        [TICKET]: () => Response.json(ticket({ status })),
      });
      fetchMock.mockImplementation(async (input, init) => {
        if (init?.method === "PATCH") {
          status = "closed";
          patches += 1;
          // Saved, and then the answer is lost.
          if (patches === 1) return Response.json({ error: { code: "x" } }, { status: 500 });
        }
        return routed(input);
      });
      const alert = () => button(closed)?.form?.querySelector('[role="alert"]')?.textContent;
      const pressed = () => button(closed)?.getAttribute("aria-pressed");
      await read();
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(
          field(),
          "Half a reply",
        );
        field().dispatchEvent(new Event("input", { bubbles: true }));
      });

      await act(async () => button(closed)?.click());
      await until(() => alert() !== undefined);

      expect(alert()).toBe(unconfirmed);
      // Not shown as closed, since nobody said so; and nothing takes the page away.
      expect(pressed()).toBe("false");
      expect(reread()).toBe(0);
      expect(field().value).toBe("Half a reply");

      await act(async () => button(closed)?.click());
      await until(() => reread() === 1);
      await read();

      expect(alert()).toBeUndefined();
      expect(pressed()).toBe("true");
      expect(field().value).toBe("Half a reply");
      expect(patches).toBe(2);
    },
  );
});

describe("a page drawn again while the ticket cannot be read (#953)", () => {
  const LOAD_ERROR = "We couldn't load this ticket. Try again in a moment.";
  const UNCONFIRMED = "We couldn't confirm it. Try again: if it went through, you'll see it here.";
  const OTHER_STAFF_ID = "5e0b1f2d-3333-4222-8333-944455556666";
  const JAR = () => jar.current as FakeCookieJar;
  const alerts = () => [...container.querySelectorAll('[role="alert"]')].map((a) => a.textContent);
  const failure = (status: number, code = "x") =>
    Response.json({ error: { code, message: "x" } }, { status });

  /** What the API answers: the ticket, a change of its status, and who asks. */
  let onRead: () => Response;
  let onPatch: () => Response;
  let who: () => Response;
  let patches: number;

  beforeEach(async () => {
    patches = 0;
    who = () => me("agent");
    onRead = () => Response.json(ticket({ status: "in_progress" }));
    onPatch = () => failure(502);
    const routed = routeFetch({
      "/v1/auth/refresh": () => Response.json(auth("agent")),
      "/v1/auth/me": () => who(),
      [TICKET]: () => onRead(),
    });
    fetchMock.mockImplementation(async (input, init) => {
      if (init?.method !== "PATCH") return routed(input);
      patches += 1;
      return onPatch();
    });
    await read();
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(
        field(),
        "Half a reply",
      );
      field().dispatchEvent(new Event("input", { bubbles: true }));
    });
  });

  /** Presses Closed fifteen minutes later: the access token is gone, so the action renews it. */
  async function closeAfterAWhile(): Promise<void> {
    JAR().reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    await act(async () => button("Closed")?.click());
    await until(() => patches === 1 && !container.textContent?.includes("Saving…"));
    // The renewed session is in new cookies, and an action that sets one has its page drawn again
    // by Next, whatever it revalidates.
    expect(JAR().get(REFRESH_COOKIE)?.value).toBe(bound(TOKENS.refresh_token));
    expect(reread()).toBe(0);
  }

  it("keeps the reply being written and what is said of the status", async () => {
    await closeAfterAWhile();
    onRead = () => failure(503);
    await read();

    expect(field()?.value).toBe("Half a reply");
    expect(button("Closed")?.getAttribute("aria-pressed")).toBe("false");
    // The page says that it is not the ticket of now, and the control that it cannot tell.
    expect(alerts()).toEqual([LOAD_ERROR, UNCONFIRMED]);
    expect(patches).toBe(1);

    // Read again at last: the error goes, the reply stays.
    onRead = () => Response.json(ticket({ status: "in_progress" }));
    await read();
    expect(alerts()).toEqual([UNCONFIRMED]);
    expect(field()?.value).toBe("Half a reply");
  });

  it("does not ask to try again what the page shows as done", async () => {
    await closeAfterAWhile();
    onRead = () => Response.json(ticket({ status: "closed" }));
    await read();

    expect(button("Closed")?.getAttribute("aria-pressed")).toBe("true");
    expect(alerts()).toEqual([]);
    const said = () => button("Closed")?.form?.querySelector('[role="status"]')?.textContent;
    expect(said()).toBe("Closed");
    expect(field()?.value).toBe("Half a reply");

    // Another status after all: the old doubt does not come back while it is saved.
    let answer: (response: Response) => void = () => {};
    const routed = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((input, init) =>
      init?.method === "PATCH"
        ? new Promise<Response>((resolve) => (answer = resolve))
        : (routed?.(input, init) as Promise<Response>),
    );
    await act(async () => button("Open")?.click());
    expect([alerts(), said()]).toEqual([[], "Saving…"]);
    answer(Response.json(ticket({ status: "open" })));
    await until(() => said() === "Saved.");
  });

  it("keeps the reply after a change that was saved, too", async () => {
    onPatch = () => Response.json(ticket({ status: "closed" }));
    await act(async () => button("Closed")?.click());
    await until(() => reread() === 1);
    onRead = () => failure(503);
    await read();

    expect(alerts()).toEqual([LOAD_ERROR]);
    expect(field()?.value).toBe("Half a reply");
  });

  it("keeps nothing for somebody else who signed in meanwhile", async () => {
    await closeAfterAWhile();
    who = () => Response.json(user("agent", { id: OTHER_STAFF_ID }));
    JAR().reset({
      [SESSION_COOKIE]: `${MARKER.split(".")[0]}.${OTHER_STAFF_ID}`,
      [ACCESS_COOKIE]: bound("theirs"),
    });
    onRead = () => failure(503);
    await read();

    expect(alerts()).toEqual([LOAD_ERROR]);
    expect(container.textContent).not.toContain("Half a reply");
    expect(field()).toBeNull();
  });

  it("keeps nothing for another ticket", async () => {
    await closeAfterAWhile();
    onRead = () => failure(503);
    // One that cannot be read either: nothing answers for it.
    await read("0f3a5c1e-2222-4222-8333-944455556666");

    expect(alerts()).toEqual([LOAD_ERROR]);
    expect(field()).toBeNull();
  });

  it("keeps nothing of a ticket they may not read any more", async () => {
    await closeAfterAWhile();
    onRead = () => failure(403, "permission_required");
    await read();

    expect(field()).toBeNull();
    expect(alerts()).not.toContain(UNCONFIRMED);
  });
});

describe("what an older ticket says of its status (#953)", () => {
  const CLOSED_AT = "2026-11-09T12:00:00Z";
  const TEXT = {
    en: {
      status: { open: "Open", in_progress: "In progress", closed: "Closed" },
      note: "This ticket is closed; replying keeps it closed.",
      load: "We couldn't load this ticket. Try again in a moment.",
      doubt: "We couldn't confirm it. Try again: if it went through, you'll see it here.",
    },
    es: {
      status: { open: "Abierto", in_progress: "En curso", closed: "Cerrado" },
      note: "Este ticket está cerrado; responder lo deja cerrado.",
      load: "No pudimos cargar este ticket. Vuelve a intentarlo en un momento.",
      doubt: "No pudimos confirmarlo. Vuelve a intentarlo: si ya se hizo, lo verás aquí.",
    },
  } as const;
  type Status = Ticket["status"];
  const failure = (status: number) =>
    Response.json({ error: { code: "x", message: "x" } }, { status });

  /** The ticket as the API has it, whether it can be read, and what the next changes come to. */
  let now: Status;
  let down: boolean;
  let refusals: number[];
  let sent: string[];
  let lang: "en" | "es";

  const text = () => TEXT[lang];
  const alerts = () => [...container.querySelectorAll('[role="alert"]')].map((a) => a.textContent);
  /** The one status button that is pressed, or null; and whether the header and the note say one. */
  const pressed = () =>
    [...container.querySelectorAll('[aria-pressed="true"]')].map((one) => one.textContent);
  const header = () => container.querySelector("h1")?.parentElement?.textContent;
  const closedOn = () =>
    [...container.querySelectorAll("dt")].some((dt) => /^(Clos|Cerr)/.test(dt.textContent ?? ""));
  const statusLine = () =>
    button(text().status.closed)?.form?.querySelector('[role="status"]')?.textContent;
  const type = (value: string) =>
    act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(
        field(),
        value,
      );
      field().dispatchEvent(new Event("input", { bubbles: true }));
    });
  /** Presses a status and waits for the answer. */
  async function change(to: Status): Promise<void> {
    const before = sent.length;
    await act(async () => button(text().status[to])?.click());
    await until(() => sent.length === before + 1 && !/Saving|Guardando/.test(statusLine() ?? ""));
  }
  /** Draws the page again, able to read the ticket or not. */
  async function redraw(able: boolean): Promise<void> {
    down = !able;
    await read();
  }

  async function start(status: Status, language: "en" | "es" = "en"): Promise<void> {
    [now, lang, down, refusals, sent] = [status, language, false, [], []];
    const routed = routeFetch({
      "/v1/auth/me": () => me("agent", language),
      [TICKET]: () =>
        down
          ? failure(503)
          : Response.json(
              ticket({
                status: now,
                closed_at: now === "closed" ? CLOSED_AT : null,
                replies: stored,
              }),
            ),
      [REPLIES]: () => {
        const refused = refusals.shift();
        if (now === "open") now = "in_progress";
        return refused
          ? failure(refused)
          : Response.json({ ...reply(), ticket_status: now }, { status: 201 });
      },
      [RESEND]: () => Response.json({ ...stored[0], email_status: "sent", ticket_status: now }),
    });
    fetchMock.mockImplementation(async (input, init) => {
      if (init?.method !== "PATCH") return routed(input);
      const { status: asked } = JSON.parse(String(init.body)) as { status: Status };
      sent.push(asked);
      const refused = refusals.shift();
      if (refused) return failure(refused);
      now = asked;
      return Response.json(ticket({ status: now }));
    });
    await read();
    await type("Half a reply");
  }

  describe.each(["en", "es"] as const)("%s", (language) => {
    it.each([
      ["closed", "open"],
      ["open", "closed"],
      ["closed", "in_progress"],
      ["in_progress", "closed"],
    ] as const)("from %s to %s, saved, and the ticket cannot be read then", async (from, to) => {
      for (const doubts of [[], [502]]) {
        await start(from, language);
        refusals = [...doubts];
        if (doubts.length > 0) await change(to);
        await change(to);
        await redraw(false);

        // The control says what was confirmed, and nothing else says what it was before.
        expect(pressed()).toEqual([text().status[to]]);
        expect(alerts()).toEqual([text().load]);
        expect(container.textContent).not.toContain(text().note);
        expect(header()).not.toContain(text().status[from]);
        expect(closedOn()).toBe(false);
        expect(field().value).toBe("Half a reply");

        // The status it had can be asked for again, and it is sent.
        const before = sent.length;
        await change(from);
        expect(sent.slice(before)).toEqual([from]);
        await redraw(true);
        expect(pressed()).toEqual([text().status[from]]);
        expect(header()).toContain(text().status[from]);
        expect(alerts()).toEqual([]);
        expect(container.textContent?.includes(text().note)).toBe(from === "closed");
        expect(closedOn()).toBe(from === "closed");
        expect(field().value).toBe("Half a reply");
        act(() => root.render(null));
      }
    });
  });

  it("lets the ticket that is read win over an answer before it", async () => {
    await start("closed");
    await change("open");
    // Somebody else closed it again meanwhile.
    now = "closed";
    await redraw(true);
    expect(pressed()).toEqual(["Closed"]);
    await redraw(false);
    expect(pressed()).toEqual(["Closed"]);
  });

  it("measures a doubt against the last status confirmed", async () => {
    await start("closed");
    await change("open");
    await redraw(false);
    refusals = [502];
    await change("closed");
    await redraw(false);

    // Closed is what the older ticket says too, but it is not what is known: it can be tried again.
    expect(pressed()).toEqual(["Open"]);
    expect(alerts()).toEqual([TEXT.en.load, TEXT.en.doubt]);
    expect(statusLine()).toBe("");
    await change("closed");
    expect(sent).toEqual(["open", "closed", "closed"]);
    expect(pressed()).toEqual(["Closed"]);
  });

  it("keeps the last status read while a change is only in doubt, but not the closed note", async () => {
    await start("closed");
    refusals = [502];
    await change("open");
    await redraw(false);

    expect(pressed()).toEqual(["Closed"]);
    expect(alerts()).toEqual([TEXT.en.load, TEXT.en.doubt]);
    expect(container.textContent).not.toContain(TEXT.en.note);
  });

  it.each([
    ["stored", []],
    ["perhaps stored", [503]],
  ] as const)("knows no status after a reply that was %s: that may move it", async (_, answers) => {
    await start("closed");
    await change("open");
    await redraw(false);
    expect(pressed()).toEqual(["Open"]);

    refusals = [...answers];
    await act(async () => button("Send reply")?.click());
    await until(
      () =>
        now === "in_progress" &&
        button("Send reply")?.form?.querySelector('[role="status"]')?.textContent !== "Sending…",
    );
    await redraw(false);
    expect(pressed()).toEqual([]);

    // So each of them can be asked for, Open too.
    await change("open");
    expect(sent).toEqual(["open", "open"]);
    expect(pressed()).toEqual(["Open"]);
    await redraw(true);
    expect(pressed()).toEqual(["Open"]);
  });

  it("does not forget a status that was read after the reply", async () => {
    await start("open");
    await act(async () => button("Send reply")?.click());
    await until(() => now === "in_progress" && reread() === 1);
    await redraw(true);
    await redraw(false);
    expect(pressed()).toEqual(["In progress"]);
  });

  it("does not offer again a reply's email that went out", async () => {
    stored = [reply({ email_status: "failed" })];
    await start("open");
    expect(line()).toContain("Not delivered");
    await act(async () => button("Try again")?.click());
    await until(() => reread() === 1);
    await redraw(false);
    expect(line()).toContain("Sent by email");
    expect(line()).not.toContain("Not delivered");
    expect(button("Try again")).toBeUndefined();

    // Read again, the thread says what it is now.
    await redraw(true);
    expect(line()).toContain("Not delivered");
    expect(button("Try again")).toBeDefined();
    await redraw(false);
    expect(line()).toContain("Not delivered");
  });
});
