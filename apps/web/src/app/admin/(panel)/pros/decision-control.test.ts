// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ReviewState } from "./actions";
import { DecisionControl, type DecisionControlText } from "./decision-control";
import { type Decision, DECISIONS } from "./pros";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const TEXT: DecisionControlText = {
  label: "Review Photo ID",
  approve: "Approve",
  reject: "Reject",
  approveQuestion: "Approve this pro?",
  confirmApprove: "Yes, approve",
  confirmReject: "Reject with this reason",
  cancel: "Cancel",
  reasonLabel: "Reason",
  reasonHint: "The pro can read this.",
  saving: "Saving…",
  saved: "Saved.",
  decided: { approved: "Approved.", rejected: "Rejected." },
  errors: {
    reason_required: "Write a reason.",
    not_found: "Not found.",
    already_reviewed: "Already reviewed.",
    not_approvable: "Not approvable.",
    pro_deleted: "Account deleted.",
    forbidden: "Not allowed.",
    unconfirmed: "Not confirmed.",
    unavailable: "Try again.",
  },
};

type Action = (previous: ReviewState, form: FormData) => Promise<ReviewState>;
let root: Root;
let container: HTMLDivElement;
let finish: (state: ReviewState) => void;
const action = vi.fn<Action>(
  () =>
    new Promise<ReviewState>((resolve) => {
      finish = resolve;
    }),
);

/** The document as the page draws it: its heading (the focus target) and the control. */
async function render(offered: readonly Decision[], confirmApproval = false) {
  await act(async () =>
    root.render(
      createElement(
        "li",
        null,
        createElement("h3", { id: "document-1", tabIndex: -1 }, "Photo ID"),
        createElement(DecisionControl, {
          action,
          offered,
          confirmApproval,
          focusAfter: "document-1",
          text: TEXT,
        }),
      ),
    ),
  );
}

const button = (name: string) =>
  [...container.querySelectorAll("button")].find(
    (b) => b.textContent === name,
  ) as HTMLButtonElement;
const status = () => container.querySelector('[role="status"]')?.textContent ?? "";

beforeEach(() => {
  action.mockClear();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("a document's decision by keyboard (#463)", () => {
  it("approving hands the focus to the document's heading and announces it", async () => {
    await render(DECISIONS);
    const approve = button("Approve");
    approve.focus();

    await act(async () => approve.closest("form")?.requestSubmit(approve));
    expect(action.mock.calls[0][1].get("decision")).toBe("approved");
    expect(status()).toBe("Saving…");
    await act(async () => finish({ error: null, saved: true }));
    // The page comes back with the document decided: nothing left to offer.
    await render([]);

    expect(document.activeElement?.id).toBe("document-1");
    expect(status()).toBe("Approved. Saved.");
    expect(container.querySelector('[role="group"]')).toBeNull(); // no empty button group
  });

  it("rejecting with a reason does the same", async () => {
    await render(DECISIONS);
    await act(async () => button("Reject").click());
    const reason = container.querySelector("textarea") as HTMLTextAreaElement;
    reason.value = "The photo is cropped.";
    const confirm = button("Reject with this reason");

    await act(async () => confirm.closest("form")?.requestSubmit(confirm));
    await act(async () => finish({ error: null, saved: true }));
    await render([]);

    expect(action.mock.calls[0][1].get("decision")).toBe("rejected");
    expect(document.activeElement?.id).toBe("document-1");
    expect(status()).toBe("Rejected. Saved.");
  });

  it("a refused decision keeps the buttons and the focus, and says why", async () => {
    await render(DECISIONS);
    const approve = button("Approve");
    approve.focus();

    await act(async () => approve.closest("form")?.requestSubmit(approve));
    await act(async () => finish({ error: "already_reviewed", saved: false }));

    expect(document.activeElement).toBe(approve);
    expect(status()).toBe("");
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("Already reviewed.");
  });

  it("a refusal because the pro was deleted says so, not that it was already reviewed (#607)", async () => {
    await render(DECISIONS);
    const approve = button("Approve");

    await act(async () => approve.closest("form")?.requestSubmit(approve));
    await act(async () => finish({ error: "pro_deleted", saved: false }));

    expect(container.querySelector('[role="alert"]')?.textContent).toBe("Account deleted.");
  });
});

describe("a decision that nobody knows was saved (#953)", () => {
  const alert = () => container.querySelector('[role="alert"]')?.textContent;
  /** Rejects with a reason; the answer is lost, and the page is read again. */
  async function rejectUnconfirmed(offeredThen: readonly Decision[]): Promise<void> {
    await render(DECISIONS);
    await act(async () => button("Reject").click());
    (container.querySelector("textarea") as HTMLTextAreaElement).value = "The photo is cropped.";
    const confirm = button("Reject with this reason");
    confirm.focus();
    await act(async () => confirm.closest("form")?.requestSubmit(confirm));
    await act(async () => finish({ error: "unconfirmed", saved: false }));
    await render(offeredThen);
  }

  it("says that it is not known while the same decision is still offered", async () => {
    await rejectUnconfirmed(DECISIONS);

    expect(alert()).toBe("Not confirmed.");
    expect(status()).toBe("");
    // The way to try again is where it was, and so is the focus.
    expect(document.activeElement).toBe(button("Reject with this reason"));
  });

  it("says what the pro is now once only the other decision is left: never Try again beside it", async () => {
    await rejectUnconfirmed(["approved"]);

    expect(alert()).toBeUndefined();
    expect(status()).toBe("Rejected.");
    expect(button("Approve")).toBeDefined();
    expect(document.activeElement?.id).toBe("document-1");

    // The other decision after all: the old doubt does not come back while it is saved.
    await act(async () => button("Approve").closest("form")?.requestSubmit(button("Approve")));
    expect([alert(), status()]).toEqual([undefined, "Saving…"]);
    await act(async () => finish({ error: "unconfirmed", saved: false }));
    expect([alert(), status()]).toEqual(["Not confirmed.", ""]);
    await render(["rejected"]);
    expect([alert(), status()]).toEqual([undefined, "Approved."]);
  });

  it("does not guess which way it went when nothing is offered any more", async () => {
    await rejectUnconfirmed([]);

    // Someone else may have decided it: its status says how, not this control.
    expect(alert()).toBe("Not confirmed.");
    expect(status()).toBe("");
    expect(document.activeElement?.id).toBe("document-1");
  });

  /** Presses a button; the ones that send are of the type submit. */
  const press = (name: string) => act(async () => button(name).click());
  /** Sends a decision, and nobody knows what became of it: both are still offered. */
  async function unconfirmed(decision: Decision, profile: boolean): Promise<void> {
    await render(DECISIONS, profile);
    await press(decision === "approved" ? "Approve" : "Reject");
    if (decision === "rejected") {
      (container.querySelector("textarea") as HTMLTextAreaElement).value = "The photo is cropped.";
    }
    if (decision === "rejected") await press("Reject with this reason");
    else if (profile) await press("Yes, approve");
    await act(async () => finish({ error: "unconfirmed", saved: false }));
    await render(DECISIONS, profile);
    expect(action).toHaveBeenCalledTimes(1);
    expect(alert()).toBe("Not confirmed.");
  }

  it.each([
    ["a pro's rejection", "rejected", true, "Approve", "Yes, approve"],
    ["a pro's approval", "approved", true, "Reject", "Reject with this reason"],
    ["a document's approval", "approved", false, "Reject", "Reject with this reason"],
  ] as const)(
    "never asks to try %s again under the opposite decision",
    async (_, decision, profile, opposite, confirm) => {
      await unconfirmed(decision, profile);

      if (profile) await press("Cancel");
      await press(opposite);

      // The one button that sends now does the opposite, and nothing was sent since.
      expect(button(confirm)).toBeDefined();
      expect([alert(), status()]).toEqual([undefined, ""]);
      expect(action).toHaveBeenCalledTimes(1);

      // It is still not known what became of the first one: said again where it can be tried again.
      await press("Cancel");
      expect(alert()).toBe("Not confirmed.");
    },
  );

  it("does not say the old doubt again while the opposite decision is being saved", async () => {
    await unconfirmed("rejected", true);
    await press("Cancel");
    await press("Approve");
    await press("Yes, approve");

    expect(action).toHaveBeenCalledTimes(2);
    expect([alert(), status()]).toEqual([undefined, "Saving…"]);
    await act(async () => finish({ error: "forbidden", saved: false }));
    expect(alert()).toBe("Not allowed.");
  });

  it("keeps saying it at the same decision, opened again", async () => {
    await unconfirmed("rejected", true);
    await press("Cancel");
    await press("Reject");

    expect(alert()).toBe("Not confirmed.");

    // Tried again: it is being saved, and only its own answer says how that went.
    (container.querySelector("textarea") as HTMLTextAreaElement).value = "The photo is cropped.";
    await press("Reject with this reason");
    expect([alert(), status()]).toEqual([undefined, "Saving…"]);
    await act(async () => finish({ error: "unconfirmed", saved: false }));
    expect([alert(), status()]).toEqual(["Not confirmed.", ""]);
  });

  it("leaves another refusal as it is, whatever is offered then", async () => {
    await render(DECISIONS);
    const approve = button("Approve");
    await act(async () => approve.closest("form")?.requestSubmit(approve));
    await act(async () => finish({ error: "not_found", saved: false }));
    await render(["rejected"]);

    expect(alert()).toBe("Not found.");
    expect(status()).toBe("");
  });
});
