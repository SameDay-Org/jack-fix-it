// @vitest-environment jsdom
import { act, type ComponentProps, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import en from "@/i18n/locales/en.json";
import es from "@/i18n/locales/es.json";
import { REFRESH_COOKIE, SESSION_COOKIE } from "@/lib/session";
import { auth, bound, FakeCookieJar, MARKER, routeFetch, user } from "@/lib/test-helpers";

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
import type { Reply, Since, Ticket } from "../tickets";
import { KeepTicket, useTell } from "./keep-ticket";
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
const type = (value: string) =>
  act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
    setter?.call(field(), value);
    field().dispatchEvent(new Event("input", { bubbles: true }));
  });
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
    await type("We fixed it.");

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

describe("a status, and a ticket that cannot be read again (#985)", () => {
  type Status = Ticket["status"];
  const failure = (status: number, code = "x") =>
    Response.json({ error: { code, message: "x" } }, { status });

  /** The ticket as the API has it, whether it can be read, and what the next writes answer. */
  let now: Status;
  let onRead: () => Response | Promise<Response>;
  let answers: Array<() => Response | Promise<Response>>;
  let who: () => Response;
  /** What the reader may do, as the API says it. */
  let mine: () => Response;
  const may = (...permissions: string[]) => Response.json({ role: "agent", permissions });
  /** Each status that was sent to the API. */
  let sent: string[];
  let words: typeof en.admin.support;

  const readable = () => {
    const closed_at = now === "closed" ? "2026-11-09T12:00:00Z" : null;
    return Response.json(ticket({ status: now, closed_at, replies: stored }));
  };
  const texts = (query: string) =>
    [...container.querySelectorAll(query)].map((one) => one.textContent);
  /** The alerts, the pressed status and the reply being written. */
  const seen = () => [texts('[role="alert"]'), texts('[aria-pressed="true"]'), field()?.value];
  /** What else speaks of the status: the badge, the closing date and the note of a closed one. */
  const older = () => [
    container.querySelector("h1")?.nextElementSibling?.textContent,
    texts("dt").includes(words.detail.closed),
    container.textContent?.includes(words.reply.closedNote),
  ];
  const statusLine = () => button(words.status.closed)?.form?.querySelector("p")?.textContent;
  const press = async (name: string, done: () => boolean) => {
    await act(async () => button(name)?.click());
    const waiting = [words.detail.saving, words.reply.sending, words.conversation.resending];
    await until(() => done() && !waiting.some((one) => container.textContent?.includes(one)));
  };
  /** Presses a status and waits for its answer. */
  const change = async (to: Status) => {
    const before = sent.length;
    await press(words.status[to], () => sent.length === before + 1);
  };
  /** Draws the page again, able to read the ticket or not. */
  const redraw = async (able: boolean, ticketId?: string) => {
    onRead = able ? readable : () => failure(503);
    await read(ticketId);
  };

  async function start(status: Status, lang: "en" | "es" = "en"): Promise<void> {
    [now, onRead, answers, sent, words] = [
      status,
      readable,
      [],
      [],
      { en, es }[lang].admin.support,
    ];
    who = () => me("agent", lang);
    mine = () => may("support_chat");
    const write = (saved: () => Response) => (answers.shift() ?? saved)();
    const routed = routeFetch({
      "/v1/auth/refresh": () => Response.json(auth("agent")),
      "/v1/auth/me": () => who(),
      "/v1/admin/me": () => mine(),
      [TICKET]: () => onRead(),
      [REPLIES]: () => write(() => Response.json(reply(), { status: 201 })),
      [RESEND]: () => write(() => Response.json(reply())),
    });
    fetchMock.mockImplementation(async (input, init) => {
      if (init?.method !== "PATCH") return routed(input);
      const { status: asked } = JSON.parse(String(init.body)) as { status: Status };
      sent.push(asked);
      return write(() => {
        now = asked;
        return Response.json(ticket({ status: now }));
      });
    });
    await read();
    await type("Half a reply");
  }

  it.each([
    ["en", "We couldn't confirm it. Try again: if it went through, you'll see it here."],
    ["es", "No pudimos confirmarlo. Vuelve a intentarlo: si ya se hizo, lo verás aquí."],
  ] as const)("a change in doubt: %s, and the same button settles it", async (lang, doubt) => {
    await start("in_progress", lang);
    // Saved, and then the answer is lost.
    answers = [() => ((now = "closed"), failure(500))];
    await change("closed");
    // Not shown as closed, since nobody said so; and nothing takes the page away.
    expect(seen()).toEqual([[doubt], [words.status.in_progress], "Half a reply"]);
    expect(reread()).toBe(0);
    // The pressed one does nothing: the doubt is about the other one, and stays.
    await act(async () => button(words.status.in_progress)?.click());
    expect(seen()[0]).toEqual([doubt]);

    await change("closed");
    await redraw(true);
    expect(seen()).toEqual([[], [words.status.closed], "Half a reply"]);
    expect(sent).toEqual(["closed", "closed"]);
  });

  it("does not ask to try again what the page shows as done, nor while the next one is saved", async () => {
    await start("in_progress");
    answers = [() => failure(502)];
    await change("closed");
    now = "closed";
    await redraw(true);
    expect([...seen(), statusLine()]).toEqual([[], ["Closed"], "Half a reply", "Closed"]);

    let answer: (response: Response) => void = () => {};
    answers = [() => new Promise<Response>((resolve) => (answer = resolve))];
    await act(async () => button("Open")?.click());
    expect([texts('[role="alert"]'), statusLine()]).toEqual([[], "Saving…"]);
    answer(Response.json(ticket({ status: "open" })));
    await until(() => statusLine() === "Saved.");
  });

  it.each(
    (["en", "es"] as const).flatMap((lang) =>
      [false, true].flatMap((doubt) => [
        ["closed", "open", lang, doubt] as const,
        ["open", "closed", lang, doubt] as const,
        ["closed", "in_progress", lang, doubt] as const,
        ["in_progress", "closed", lang, doubt] as const,
      ]),
    ),
  )("saved, from %s to %s, and not read then (%s, after a doubt: %s)", async (...row) => {
    const [from, to, lang, doubt] = row;
    await start(from, lang);
    if (doubt) answers = [() => failure(502)];
    if (doubt) await change(to);
    await change(to);
    await redraw(false);
    // The control says what was confirmed, and nothing else says what it was before.
    expect(seen()).toEqual([[words.detail.loadError], [words.status[to]], "Half a reply"]);
    expect(older()).toEqual([undefined, false, false]);

    // The status it had can be asked for again, and it is sent.
    await change(from);
    expect(sent.at(-1)).toBe(from);
    await redraw(true);
    expect(seen()).toEqual([[], [words.status[from]], "Half a reply"]);
    expect(older()).toEqual([words.status[from], from === "closed", from === "closed"]);
  });

  it("lets a ticket that is read win, and measures a doubt against the last status known", async () => {
    await start("closed");
    await change("open");
    // Somebody else closed it again meanwhile.
    now = "closed";
    await redraw(true);
    await redraw(false);
    expect(seen()[1]).toEqual(["Closed"]);

    await change("open");
    answers = [() => failure(502)];
    await change("closed");
    await redraw(false);
    // Closed is what the older ticket says too, but it is not what is known: it can be tried again.
    const { loadError, errors } = words.detail;
    expect(seen()).toEqual([[loadError, errors.unconfirmed], ["Open"], "Half a reply"]);
    expect(statusLine()).toBe("");
    await change("closed");
    expect([sent, seen()[1]]).toEqual([["open", "open", "closed", "closed"], ["Closed"]]);
  });

  it("outlives a session renewed after a while, for the same person, ticket and access only", async () => {
    const id = "5e0b1f2d-3333-4222-8333-944455556666";
    const cookies = jar.current as FakeCookieJar;
    await start("closed");
    const { loadError, errors } = words.detail;
    // The access token is gone after fifteen minutes, so the action renews the session. That sets
    // cookies, and Next then has the page drawn again whatever the action revalidates.
    cookies.reset({ [SESSION_COOKIE]: MARKER, [REFRESH_COOKIE]: bound("rt-old") });
    answers = [() => failure(502)];
    await change("open");
    expect(reread()).toBe(0);
    await redraw(false);
    expect(seen()).toEqual([[loadError, errors.unconfirmed], ["Closed"], "Half a reply"]);
    expect([older(), sent]).toEqual([[undefined, false, false], ["open"]]);

    await redraw(false, id);
    expect(seen()).toEqual([[loadError], [], undefined]);

    await redraw(true);
    await type("Half a reply");
    who = () => Response.json(user("agent", { id }));
    cookies.set(SESSION_COOKIE, `${MARKER.split(".")[0]}.${id}`);
    await redraw(false);
    expect(seen()).toEqual([[loadError], [], undefined]);

    await redraw(true);
    onRead = () => failure(403, "permission_required");
    await read();
    expect([field(), container.textContent?.includes(loadError)]).toEqual([null, false]);
  });

  it.each([
    ["a reply that was stored", "Send reply", undefined],
    ["a new try of an email", "Try again", undefined],
    ["a new try that was refused", "Try again", () => failure(409, "reply_already_sent")],
  ] as const)("keeps nothing after %s, until it is read again", async (_, name, answer) => {
    stored = [reply({ email_status: "failed" })];
    await start("open");
    if (answer) answers = [answer];
    await press(name, () => reread() === 1);
    await change("closed");
    await redraw(false);
    expect(seen()).toEqual([[words.detail.loadError], [], undefined]);
    await redraw(true);
    await redraw(false);
    expect(seen()).toEqual([[words.detail.loadError], ["Closed"], ""]);
  });

  const refused = (status: number, code: string) => () => failure(status, code);
  const outage = refused(503, "busy");
  const silence = () => Promise.reject(new TypeError("no answer"));
  it.each([
    ["it fails", "may read it", outage, () => may("support_chat")],
    ["it gives no answer", "may read it", silence, () => may("support_chat")],
    ["it asks to wait", "may read it", refused(429, "rate_limited"), () => may("support_chat")],
    ["it fails", "may do what is not known", outage, outage],
    ["it fails", "may do what is not known", outage, refused(429, "rate_limited")],
  ])("keeps the ticket when %s and the reader %s", async (_, __, on, list) => {
    await start("open");
    [onRead, mine] = [on, list];
    await read();
    expect(seen()).toEqual([[words.detail.loadError], ["Open"], "Half a reply"]);
  });

  it.each(
    (["en", "es"] as const).flatMap((lang) =>
      (
        [
          ["the ticket answers 401", refused(401, "invalid_token"), () => may("support_chat")],
          ["the ticket answers 403", refused(403, "forbidden"), () => may("support_chat")],
          ["the list is without it", outage, () => may("manage_requests")],
          ["the list is empty", silence, () => may()],
          ["the list answers 401", outage, refused(401, "invalid_token")],
          ["the list answers 403", outage, refused(403, "forbidden")],
        ] as const
      ).map((row) => [lang, ...row] as const),
    ),
  )(
    "keeps nothing when the reader may not read it any more (%s): %s",
    async (lang, _, on, list) => {
      await start("open", lang);
      [onRead, mine] = [on, list];
      await read();
      expect([field(), texts("[aria-pressed]"), texts("dl")]).toEqual([null, [], []]);
      expect(texts('[role="alert"]')).toHaveLength(1);

      // They may again, but it is still not read: nothing of it comes back before it is.
      mine = () => may("support_chat");
      await redraw(false);
      expect([seen(), texts("dl")]).toEqual([[[words.detail.loadError], [], undefined], []]);
      await redraw(true);
      expect(seen()).toEqual([[], [words.status.open], ""]);
    },
  );

  // What each answer to an action says, and whether the ticket may stay after it: only a refusal of
  // the reader (401, 403) or of the ticket (404) ends it, whatever the words are, and at once.
  const ANSWERS = [
    ["change", 401, "invalid_token", "unavailable", false],
    ["change", 403, "permission_required", "forbidden", false],
    ["change", 404, "ticket_not_found", "not_found", false],
    ["change", 422, "validation_error", "unavailable", true],
    ["change", 429, "rate_limited", "unavailable", true],
    ["change", 503, "busy", "unconfirmed", true],
    ["reply", 401, "invalid_token", "unavailable", false],
    ["reply", 403, "permission_required", "forbidden", false],
    ["reply", 404, "ticket_not_found", "not_found", false],
    ["reply", 409, "idempotency_key_reused", "unavailable", true],
    ["reply", 422, "validation_error", "invalid", true],
    ["reply", 429, "staff_reply_limit", "staff_limit", true],
    ["reply", 429, "rate_limited", "unavailable", true],
    ["reply", 503, "busy", "unavailable", true],
    ["email", 401, "invalid_token", "unavailable", false],
    ["email", 403, "permission_required", "forbidden", false],
    ["email", 404, "ticket_not_found", "not_found", false],
  ] as const;
  it.each(
    (["en", "es"] as const).flatMap((lang) =>
      [false, true].flatMap((older) => ANSWERS.map((row) => [lang, older, ...row] as const)),
    ),
  )("%s, on an older ticket: %s: a %s answered %i %s", async (lang, older, ...row) => {
    const [verb, status, code, key, stays] = row;
    stored = [reply({ email_status: "failed" })];
    await start("open", lang);
    mine = outage;
    if (older) await redraw(false);
    const { detail, reply: form, conversation } = words;
    const [name, why] = {
      change: [words.status.closed, detail.errors[key as keyof typeof detail.errors]],
      reply: [form.send, form.errors[key as keyof typeof form.errors]],
      email: [conversation.retry, ""],
    }[verb];
    answers = [refused(status, code)];
    await press(name, () => answers.length === 0);
    // What ends it is read again too: nothing that the browser keeps of it for Back is used then.
    if (!stays) expect(reread()).toBe(1);
    // A reply that may have been stored may have moved the ticket: no status is known then.
    const known = verb === "reply" && status === 503 ? [] : [words.status.open];
    const kept = [[detail.loadError, why], known, "Half a reply"];
    const nothing = [[detail.loadError], [], undefined];
    // Before any new read, on a ticket that was read as on an older one.
    const fresh = [[why], [words.status.open], "Half a reply"];
    expect([seen(), texts("dl").length]).toEqual(stays ? [older ? kept : fresh, 1] : [nothing, 0]);

    // Not read again, twice: also once they may read it, nothing comes back before it is.
    await redraw(false);
    expect([seen(), texts("dl").length]).toEqual(stays ? [kept, 1] : [nothing, 0]);
    mine = () => may("support_chat");
    await redraw(false);
    expect([seen(), texts("dl").length]).toEqual(stays ? [kept, 1] : [nothing, 0]);
    await redraw(true);
    expect(seen()).toEqual(stays ? fresh : [[], [words.status.open], ""]);
  });

  it("keeps a ticket that was read with the answer, as Next draws them: in one go", async () => {
    const Answered = ({ answer }: { answer: { since: Since | null } }) => {
      useTell(answer, answer.since);
      return "The ticket";
    };
    const draw = (children?: ComponentProps<typeof KeepTicket>["children"]) =>
      act(async () => root.render(createElement(KeepTicket, { notRead: "Not read. " }, children)));
    for (const since of [null, { lost: true }, null, { denied: true }] as const) {
      await draw(createElement(Answered, { answer: { since } }));
      expect(container.textContent).toBe("The ticket");
    }
    await draw();
    expect(container.textContent).toBe("Not read. The ticket");
  });

  it("keeps a reply that was not stored, or may have been: then no status is known", async () => {
    await start("open");
    const { loadError } = words.detail;
    const { ticket_limit, unavailable } = words.reply.errors;
    answers = [() => failure(409, "ticket_reply_limit")];
    await press("Send reply", () => texts('[role="alert"]').length === 1);
    await redraw(false);
    expect(seen()).toEqual([[loadError, ticket_limit], ["Open"], "Half a reply"]);

    answers = [() => failure(503)];
    await press("Send reply", () => texts('[role="alert"]').includes(unavailable));
    expect(seen()).toEqual([[loadError, unavailable], [], "Half a reply"]);
    // So each status can be asked for, the one that was read too.
    await change("open");
    expect([sent, seen()[1]]).toEqual([["open"], ["Open"]]);

    // The action itself fails, and the form is drawn again with its text (`KeepReply`).
    vi.spyOn(console, "error").mockImplementation(() => {});
    (jar.current as FakeCookieJar).reset({});
    await press("Send reply", () => texts('[aria-pressed="true"]').length === 0);
    expect(seen()).toEqual([[loadError, unavailable], [], "Half a reply"]);
    signIn(jar.current as FakeCookieJar);
    await redraw(true);
    expect(seen()).toEqual([[unavailable], ["Open"], "Half a reply"]);
  });
});
