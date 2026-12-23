// @vitest-environment jsdom
import { act, createElement } from "react";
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

import { REPLY_MAX_LENGTH } from "../tickets";
import { ReplyForm, type ReplyFormText } from "./reply-form";

const TICKET_ID = "0f3a5c1e-1111-4222-8333-944455556666";
const NONCE = "11111111-2222-4333-8444-555555555555";
const NEXT = "99999999-2222-4333-8444-555555555555";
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
  await act(async () => finish?.({ error: null, sent: 0, email: null, nonce: NONCE, text: "" }));
  act(() => root.unmount());
  container.remove();
  sendReply.mockReset();
});

const mount = (text: Partial<ReplyFormText> = {}) =>
  act(async () =>
    root.render(
      createElement(ReplyForm, { ticketId: TICKET_ID, nonce: NONCE, text: { ...TEXT, ...text } }),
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
const answer = (state: Partial<ReplyState>) =>
  act(async () =>
    finish?.({ error: null, sent: 0, email: null, nonce: NONCE, text: "", ...state }),
  );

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

    await type("Hello");
    expect(count()).toBe(`5 / ${REPLY_MAX_LENGTH} characters`);
    expect(send().hasAttribute("aria-disabled")).toBe(false);

    await type("  \n ");
    expect(send().getAttribute("aria-disabled")).toBe("true");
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
    // While it goes: said, and a second click sends nothing more.
    expect(said()).toBe("Sending…");
    expect(send().getAttribute("aria-disabled")).toBe("true");
    expect(send().disabled).toBe(false);
    await click();
    expect(sendReply).toHaveBeenCalledTimes(1);

    await answer({ sent: 1, email: "sent", nonce: NEXT });
    expect(field().value).toBe("");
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
      await answer({ sent: 1, email, nonce: NEXT });

      expect(said()).toBe(`DONE:${email}`);
      expect(field().value).toBe("");
    },
  );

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
