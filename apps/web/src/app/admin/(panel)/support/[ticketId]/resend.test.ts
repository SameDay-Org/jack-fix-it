// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import type { ResendError, ResendState } from "../actions";

const { resendReply } = vi.hoisted(() => ({
  resendReply: vi.fn<(ticketId: string, replyId: string) => Promise<ResendState>>(),
}));
vi.mock("../actions", () => ({ resendReply }));

import { ReplyEmail, type ResendText } from "./resend";

const TICKET_ID = "0f3a5c1e-1111-4222-8333-944455556666";
const REPLY_ID = "9a8b7c6d-1111-4222-8333-944455556666";
const ERRORS: readonly ResendError[] = [
  "attempt_limit",
  "already_sent",
  "sending",
  "unconfirmed",
  "no_recipient",
  "staff_limit",
  "daily_cap",
  "not_found",
  "forbidden",
  "unavailable",
];
const TEXT: ResendText = {
  failed: "Not delivered",
  retry: "Try again",
  sending: "Sending…",
  stillFailed: "STILL",
  doubt: "DOUBT",
  errors: Object.fromEntries(ERRORS.map((key) => [key, `ERROR:${key}`])) as Record<
    ResendError,
    string
  >,
};

let root: Root;
let container: HTMLDivElement;
/** Ends the request the action is waiting on. */
let finish: ((state: ResendState) => void) | undefined;

beforeEach(async () => {
  resendReply.mockImplementation(
    () =>
      new Promise<ResendState>((resolve) => {
        finish = resolve;
      }),
  );
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () =>
    root.render(
      createElement(ReplyEmail, {
        ticketId: TICKET_ID,
        replyId: REPLY_ID,
        read: "failed",
        answerable: true,
        status: { sent: "SENT", sending: "ON ITS WAY", unconfirmed: "UNCONFIRMED" },
        text: TEXT,
      }),
    ),
  );
});

afterEach(async () => {
  // A request a test left waiting is ended: React queues actions one after another, across
  // roots, so one that never ends would hold back every action of the tests after it.
  await act(async () => finish?.({ error: null, email: null, since: null }));
  act(() => root.unmount());
  container.remove();
  resendReply.mockReset();
});

const retry = () => container.querySelector("button");
const said = () => container.querySelector('[role="status"]')?.textContent;
const alert = () => container.querySelector('[role="alert"]')?.textContent ?? null;
const click = () => act(async () => retry()?.click());
const answer = (state: Omit<ResendState, "since">) =>
  act(async () => finish?.({ ...state, since: null }));

describe("a reply that was not delivered (#776)", () => {
  it("says so, with a button that tries again and is never disabled", () => {
    expect(container.textContent).toContain("Not delivered");
    expect(retry()?.textContent).toBe("Try again");
    expect(retry()?.type).toBe("submit");
    expect(retry()?.disabled).toBe(false);
    expect(alert()).toBeNull();
  });

  it("tries again once through the action for this reply, and says it is sending", async () => {
    await click();

    expect(resendReply).toHaveBeenCalledTimes(1);
    expect(resendReply.mock.calls[0]?.slice(0, 2)).toEqual([TICKET_ID, REPLY_ID]);
    expect(said()).toBe("Sending…");
    expect(retry()?.getAttribute("aria-disabled")).toBe("true");
    expect(retry()?.disabled).toBe(false);
    await click();
    // The click made while it went is dropped, not kept for when the first try ends.
    await answer({ error: null, email: "failed" });
    expect(resendReply).toHaveBeenCalledTimes(1);
  });

  it("says when it was not delivered this time either, and offers another try", async () => {
    await click();
    await answer({ error: null, email: "failed" });

    expect(said()).toBe("STILL");
    expect(retry()?.textContent).toBe("Try again");
    expect(retry()?.hasAttribute("aria-disabled")).toBe(false);
    expect(alert()).toBeNull();
  });

  it("says the same refusal again after another try, not only once", async () => {
    await click();
    await answer({ error: "unavailable", email: null });
    expect(alert()).not.toBeNull();
    const first = alert();

    await click();
    // While the new try goes the old refusal is not shown, so the same one is said again.
    expect(alert()).toBeNull();
    await answer({ error: "unavailable", email: null });
    expect(alert()).toBe(first);
  });

  it.each(ERRORS)(
    "says why it was refused (%s), and offers no try that cannot work",
    async (error) => {
      await click();
      await answer({ error, email: null });

      expect(alert()).toBe(`ERROR:${error}`);
      expect(container.textContent).toContain("Not delivered");
      // Offered again only when another try can get past it: the API was not reached.
      expect(retry() === null).toBe(error !== "unavailable");
    },
  );
});
