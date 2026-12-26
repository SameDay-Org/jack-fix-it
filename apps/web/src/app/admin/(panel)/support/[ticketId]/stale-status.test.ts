// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { FakeCookieJar, routeFetch } from "@/lib/test-helpers";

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
import type { Reply } from "../tickets";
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
const read = async () => {
  const page = await TicketPage({ params: Promise.resolve({ ticketId: TICKET_ID }) });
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
