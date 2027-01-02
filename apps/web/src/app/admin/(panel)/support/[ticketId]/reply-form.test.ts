// @vitest-environment jsdom
import { act, Component, createElement, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import type { ReplyError, ReplyState } from "../actions";

const { sendReply } = vi.hoisted(() => ({
  sendReply:
    vi.fn<(ticketId: string, previous: ReplyState, form: FormData) => Promise<ReplyState>>(),
}));
vi.mock("../actions", () => ({ sendReply }));

import { REPLY_MAX_LENGTH, type ReplyEmailStatus } from "../tickets";
import { ReplyForm, type ReplyFormText } from "./reply-form";

const TICKET_ID = "0f3a5c1e-1111-4222-8333-944455556666";
const NONCE = "11111111-2222-4333-8444-555555555555";
const NEXT = "99999999-2222-4333-8444-555555555555";
const REPLY_ID = "9a8b7c6d-1111-4222-8333-944455556666";
const OTHER_REPLY = "7a8b7c6d-1111-4222-8333-944455556666";
/** No reply stored yet: what the form starts from. */
const IDLE: ReplyState = {
  error: null,
  sent: 0,
  email: null,
  replyId: null,
  nonce: NONCE,
  text: "",
  since: null,
};
const ERRORS: readonly ReplyError[] = [
  "blank",
  "too_long",
  "invalid",
  "no_recipient",
  "ticket_limit",
  "staff_limit",
  "daily_cap",
  "not_found",
  "forbidden",
  "unavailable",
];
const TEXT: ReplyFormText = {
  label: "Your reply",
  to: "Sent by email to the account's email.",
  unverified: null,
  characters: "characters",
  send: "Send reply",
  sending: "Sending…",
  closedNote: null,
  done: {
    sent: "DONE:sent",
    failed: "DONE:failed",
    sending: "DONE:sending",
    unconfirmed: "DONE:unconfirmed",
  },
  notDelivered: "NOT DELIVERED",
  errors: Object.fromEntries(ERRORS.map((key) => [key, `ERROR:${key}`])) as Record<
    ReplyError,
    string
  >,
};

let root: Root;
let container: HTMLDivElement;
/** Ends the request the action is waiting on. */
let finish: ((state: ReplyState) => void) | undefined;

beforeEach(() => {
  sendReply.mockImplementation(
    () =>
      new Promise<ReplyState>((resolve) => {
        finish = resolve;
      }),
  );
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  // A request a test left waiting is ended: React queues actions one after another, across
  // roots, so one that never ends would hold back every action of the tests after it.
  await act(async () => finish?.(IDLE));
  act(() => root.unmount());
  container.remove();
  sendReply.mockReset();
});

type Thread = { id: string; email_status: ReplyEmailStatus }[];
/** Draws the form; again with another `thread`, it is the page read again (the same form). */
const mount = (text: Partial<ReplyFormText> = {}, thread: Thread = []) =>
  act(async () =>
    root.render(
      createElement(ReplyForm, {
        ticketId: TICKET_ID,
        nonce: NONCE,
        thread,
        text: { ...TEXT, ...text },
      }),
    ),
  );
const field = () => container.querySelector("textarea") as HTMLTextAreaElement;
const send = () => container.querySelector('button[type="submit"]') as HTMLButtonElement;
const nonce = () => (container.querySelector('input[name="nonce"]') as HTMLInputElement).value;
const said = () => container.querySelector('[role="status"]')?.textContent;
const alert = () => container.querySelector('[role="alert"]')?.textContent ?? null;
const count = () => container.querySelector('[id$="-count"]')?.textContent;

async function type(text: string): Promise<void> {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(
      field(),
      text,
    );
    field().dispatchEvent(new Event("input", { bubbles: true }));
  });
}
const click = () => act(async () => send().click());
const answer = (state: Partial<ReplyState>) => act(async () => finish?.({ ...IDLE, ...state }));

describe("the reply form (#776)", () => {
  it("counts what is typed and lets a text go only when there is one", async () => {
    await mount();
    expect(count()).toBe(`0 / ${REPLY_MAX_LENGTH} characters`);
    expect(send().getAttribute("aria-disabled")).toBe("true");
    expect(field().maxLength).toBe(REPLY_MAX_LENGTH);
    // The field says where the email goes and how much is typed, to a screen reader too.
    const described = (field().getAttribute("aria-describedby") ?? "").split(" ");
    expect(described.map((id) => document.getElementById(id)?.textContent)).toEqual([
      "Sent by email to the account's email.",
      `0 / ${REPLY_MAX_LENGTH} characters`,
    ]);
    // So does the button: it says what sending does.
    const button = send().getAttribute("aria-describedby") ?? "";
    expect(document.getElementById(button)?.textContent).toBe(
      "Sent by email to the account's email.",
    );

    await type("Hello");
    expect(count()).toBe(`5 / ${REPLY_MAX_LENGTH} characters`);
    expect(send().hasAttribute("aria-disabled")).toBe(false);

    await type("  \n ");
    expect(send().getAttribute("aria-disabled")).toBe("true");
    // The count is the field's own length, the one its `maxLength` stops at: spaces count.
    expect(count()).toBe(`4 / ${REPLY_MAX_LENGTH} characters`);
    // Never `disabled`: the button keeps the keyboard's focus.
    expect(send().disabled).toBe(false);
  });

  it("sends nothing while the field is blank", async () => {
    await mount();
    await click();
    await type("   ");
    await click();
    expect(sendReply).not.toHaveBeenCalled();
  });

  it("sends the text and the form's nonce once, says so, then clears the field for the next reply", async () => {
    await mount();
    await type("We fixed it.");
    await click();

    expect(sendReply).toHaveBeenCalledTimes(1);
    const [ticketId, , form] = sendReply.mock.calls[0] ?? [];
    expect(ticketId).toBe(TICKET_ID);
    expect(form?.get("body")).toBe("We fixed it.");
    expect(form?.get("nonce")).toBe(NONCE);
    // While it goes: said, the field is not edited (the answer clears it), and a second click
    // sends nothing more.
    expect(said()).toBe("Sending…");
    expect(field().readOnly).toBe(true);
    expect(send().getAttribute("aria-disabled")).toBe("true");
    expect(send().disabled).toBe(false);
    await click();
    expect(sendReply).toHaveBeenCalledTimes(1);

    await answer({ sent: 1, email: "sent", nonce: NEXT });
    expect(field().value).toBe("");
    expect(field().readOnly).toBe(false);
    expect(count()).toBe(`0 / ${REPLY_MAX_LENGTH} characters`);
    expect(said()).toBe("DONE:sent");
    expect(alert()).toBeNull();
    // The next reply is another one to the API.
    expect(nonce()).toBe(NEXT);
    // The click made while it went was dropped, not kept for later.
    expect(sendReply).toHaveBeenCalledTimes(1);
  });

  it("keeps the text when the reply was not stored, says why, and sends it again as the same reply", async () => {
    await mount();
    await type("We fixed it.");
    await click();
    await answer({ error: "staff_limit", text: "We fixed it." });

    expect(field().value).toBe("We fixed it.");
    expect(alert()).toBe("ERROR:staff_limit");
    expect(said()).toBe("");
    expect(field().getAttribute("aria-invalid")).toBe("true");
    const described = (field().getAttribute("aria-describedby") ?? "").split(" ");
    expect(document.getElementById(described.at(-1) ?? "")?.textContent).toBe("ERROR:staff_limit");
    expect(send().hasAttribute("aria-disabled")).toBe(false);

    await click();
    expect(sendReply).toHaveBeenCalledTimes(2);
    expect(sendReply.mock.calls[1]?.[2].get("nonce")).toBe(NONCE);
    expect(sendReply.mock.calls[1]?.[2].get("body")).toBe("We fixed it.");
    // While it goes the old refusal is not shown, so the same one again is said again.
    expect(alert()).toBeNull();
    await answer({ error: "staff_limit", text: "We fixed it." });
    expect(alert()).toBe("ERROR:staff_limit");
  });

  it("keeps the text when the browser cannot reach the server, and sends it again as the same reply", async () => {
    // React reports the error it hands to the form's boundary; the test need not print it.
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    await mount();
    // A first reply goes: the next one has a nonce of its own.
    await type("First.");
    await click();
    await answer({ sent: 1, email: "sent", nonce: NEXT });

    sendReply.mockImplementationOnce(() => Promise.reject(new TypeError("Failed to fetch")));
    await type("We fixed it.");
    await click();

    expect(field().value).toBe("We fixed it.");
    expect(alert()).toBe("ERROR:unavailable");
    // Drawn again, the form still says where the reply goes.
    expect(container.querySelector('[id$="-to"]')?.textContent).toBe(TEXT.to);
    expect(field().readOnly).toBe(false);
    expect(nonce()).toBe(NEXT);

    await click();
    expect(sendReply).toHaveBeenCalledTimes(3);
    expect(sendReply.mock.calls[2]?.[2].get("body")).toBe("We fixed it.");
    expect(sendReply.mock.calls[2]?.[2].get("nonce")).toBe(NEXT);
    quiet.mockRestore();
  });

  it("lets an error of the form's own drawing reach the panel's error page", async () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    // The panel's error page, as far as the form can tell.
    class Panel extends Component<{ children: ReactNode }, { failed: boolean }> {
      override state = { failed: false };
      static getDerivedStateFromError() {
        return { failed: true };
      }
      override render() {
        return this.state.failed ? createElement("p", null, "PANEL ERROR") : this.props.children;
      }
    }
    await act(async () =>
      root.render(
        createElement(
          Panel,
          null,
          createElement(ReplyForm, {
            ticketId: TICKET_ID,
            nonce: NONCE,
            thread: [],
            text: null as unknown as ReplyFormText,
          }),
        ),
      ),
    );

    expect(container.textContent).toBe("PANEL ERROR");
    expect(field()).toBeNull();
    quiet.mockRestore();
  });

  it.each(ERRORS)("has a message of its own for %s", async (error) => {
    await mount();
    await type("Hello");
    await click();
    await answer({ error, text: "Hello" });

    expect(alert()).toBe(`ERROR:${error}`);
    expect(field().value).toBe("Hello");
  });

  it.each(["failed", "sending", "unconfirmed"] as const)(
    "says when the reply was stored and its email is %s",
    async (email) => {
      await mount();
      await type("Hello");
      await click();
      await answer({ sent: 1, email, replyId: REPLY_ID, nonce: NEXT });

      // The thread has no such reply yet: there is nothing to see above (#985).
      expect(said()).toBe(email === "failed" ? "NOT DELIVERED" : `DONE:${email}`);
      expect(field().value).toBe("");
      await mount({}, [{ id: REPLY_ID, email_status: email }]);
      expect(said()).toBe(`DONE:${email}`);
    },
  );

  // B1 of #862: the line is the form's last answer, and the thread above is read again after
  // it. Left alone it went on saying "not delivered" beside a reply that says "Sent by email".
  it("takes its line about a reply's email away once a new try delivered it", async () => {
    await mount();
    await type("Hello");
    await click();
    await answer({ sent: 1, email: "failed", replyId: REPLY_ID, nonce: NEXT });

    // The page read again after the send: the thread says the same, so the line stays.
    await mount({}, [{ id: REPLY_ID, email_status: "failed" }]);
    expect(said()).toBe("DONE:failed");
    // Another reply's email is not this line's business, before it in the thread or after.
    await mount({}, [
      { id: OTHER_REPLY, email_status: "sent" },
      { id: REPLY_ID, email_status: "failed" },
    ]);
    expect(said()).toBe("DONE:failed");
    await mount({}, [
      { id: REPLY_ID, email_status: "failed" },
      { id: OTHER_REPLY, email_status: "sending" },
    ]);
    expect(said()).toBe("DONE:failed");

    // Try again delivered it and the page was read again: the thread says "sent" of it.
    await mount({}, [
      { id: OTHER_REPLY, email_status: "sent" },
      { id: REPLY_ID, email_status: "sent" },
    ]);
    expect(said()).toBe("");
    // Nothing else of the form moved: a text being typed is still there.
    expect(alert()).toBeNull();
    expect(nonce()).toBe(NEXT);
  });

  it.each([
    ["sending", "sent"],
    ["sending", "failed"],
    ["unconfirmed", "sent"],
    ["failed", "sending"],
  ] as const)(
    "no longer says a reply's email is %s once the thread says %s",
    async (email, later) => {
      await mount();
      await type("Hello");
      await click();
      await answer({ sent: 1, email, replyId: REPLY_ID, nonce: NEXT });
      await mount({}, [{ id: REPLY_ID, email_status: email }]);
      expect(said()).toBe(`DONE:${email}`);

      await type("The next one");
      await mount({}, [{ id: REPLY_ID, email_status: later }]);

      expect(said()).toBe("");
      expect(field().value).toBe("The next one");
    },
  );

  it("goes on saying a reply was sent while the thread says so", async () => {
    await mount();
    await type("Hello");
    await click();
    await answer({ sent: 1, email: "sent", replyId: REPLY_ID, nonce: NEXT });

    await mount({}, [{ id: REPLY_ID, email_status: "sent" }]);

    expect(said()).toBe("DONE:sent");
  });

  it("says the ticket is closed, and that a visitor's address is not verified, when told so", async () => {
    await mount({
      to: "Sent by email to rosa@example.com.",
      unverified: "Address typed by the visitor, not verified.",
      closedNote: "This ticket is closed; replying keeps it closed.",
    });

    expect(container.textContent).toContain(
      "Sent by email to rosa@example.com. Address typed by the visitor, not verified.",
    );
    expect(container.textContent).toContain("This ticket is closed; replying keeps it closed.");
  });
});
