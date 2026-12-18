// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import en from "@/i18n/locales/en.json";

import { SupportForm } from "./support-form";
import type { SupportFormText, SupportInput, SupportResult } from "./types";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const COPY = en.support.form;
const TEXT: SupportFormText = {
  ...COPY,
  messageHint: COPY.messageHint.replace("{{max}}", "2000"),
  fieldErrors: {
    name: COPY.fieldErrors.name.replace("{{max}}", "80"),
    email: COPY.fieldErrors.email,
    topic: COPY.fieldErrors.topic,
    message: COPY.fieldErrors.message.replace("{{max}}", "2000"),
  },
  errors: {
    ...COPY.errors,
    rate_limited: COPY.errors.rate_limited.replace("{{email}}", "support@johngotit.com"),
  },
};

let root: Root;
let container: HTMLDivElement;
let send: ReturnType<typeof vi.fn<(input: SupportInput) => Promise<SupportResult>>>;

beforeEach(async () => {
  send = vi.fn(async (): Promise<SupportResult> => ({ kind: "sent" }));
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () =>
    root.render(createElement(SupportForm, { locale: "es", text: TEXT, send })),
  );
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

type Control = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
const control = (id: string) => document.getElementById(id) as Control;
const submitButton = () => container.querySelector<HTMLButtonElement>('button[type="submit"]')!;
const alertText = () => container.querySelector('[role="alert"]')?.textContent ?? null;
const statuses = () =>
  [...container.querySelectorAll('[role="status"]')].map((node) => node.textContent);

/** Types into a field as React sees it. */
async function fill(id: string, value: string): Promise<void> {
  const node = control(id);
  const prototype = Object.getPrototypeOf(node) as object;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value")?.set?.call(node, value);
    node.dispatchEvent(
      new Event(node instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }),
    );
  });
}

async function fillAll(): Promise<void> {
  await fill("support-name", "Ana Probe");
  await fill("support-email", "ana@example.com");
  await fill("support-topic", "safety");
  await fill("support-message", "Someone <b>asked</b> me to pay outside the app.");
}

/** Presses Send as a person does: the button takes the focus, then the form goes. */
async function press(): Promise<void> {
  await act(async () => {
    submitButton().focus();
    submitButton().click();
  });
}

describe("the support form (#644)", () => {
  it("lets Send work once the form runs in the browser (Vault on #742)", () => {
    // The server's HTML has it disabled (support-page.test.ts): nothing goes before the script.
    expect(submitButton().disabled).toBe(false);
    // The server's "not ready" line is gone once the script runs (#750).
    expect(container.textContent).not.toContain(TEXT.notReady.split("{{")[0]);
  });

  it("names every field that is not right, focuses the first, and sends nothing", async () => {
    await press();

    expect(send).not.toHaveBeenCalled();
    for (const field of ["name", "email", "topic", "message"] as const) {
      const node = control(`support-${field}`);
      expect(node.getAttribute("aria-invalid")).toBe("true");
      const error = document.getElementById(`support-${field}-error`);
      expect(error?.textContent).toBe(TEXT.fieldErrors[field]);
      expect(node.getAttribute("aria-describedby")).toContain(`support-${field}-error`);
    }
    expect(document.activeElement).toBe(control("support-name"));
  });

  it("points at the email when only the email is wrong", async () => {
    await fillAll();
    await fill("support-email", "ana@example");
    await press();

    expect(send).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(control("support-email"));
    expect(control("support-name").getAttribute("aria-invalid")).toBeNull();
    expect(document.getElementById("support-email-error")?.textContent).toBe(
      TEXT.fieldErrors.email,
    );
  });

  it("sends what was typed with the page's language, says it is sending, and sends once", async () => {
    let finish: (result: SupportResult) => void = () => {};
    send.mockImplementation(() => new Promise((resolve) => (finish = resolve)));
    await fillAll();
    await press();

    expect(send).toHaveBeenCalledWith({
      name: "Ana Probe",
      email: "ana@example.com",
      topic: "safety",
      message: "Someone <b>asked</b> me to pay outside the app.",
      website: "",
      locale: "es",
    });
    expect(statuses()).toContain(TEXT.sending);
    expect(submitButton().getAttribute("aria-disabled")).toBe("true");
    await press();
    expect(send).toHaveBeenCalledTimes(1);
    await act(async () => finish({ kind: "sent" }));
  });

  it("once sent, clears the form and says so, taking the focus", async () => {
    await fillAll();
    await press();

    for (const id of ["support-name", "support-email", "support-topic", "support-message"]) {
      expect(control(id).value).toBe("");
    }
    const done = [...container.querySelectorAll<HTMLElement>('[role="status"]')].find(
      (node) => node.textContent === TEXT.sent,
    );
    expect(done).toBeDefined();
    expect(document.activeElement).toBe(done);
    expect(alertText()).toBeNull();
  });

  it.each([
    ["invalid", TEXT.errors.invalid],
    ["rate_limited", TEXT.errors.rate_limited],
    ["unavailable", TEXT.errors.unavailable],
  ] as const)("a %s refusal keeps what was typed and says what to do", async (error, words) => {
    send.mockResolvedValue({ kind: "error", error });
    await fillAll();
    await press();

    expect(alertText()).toBe(words);
    expect(control("support-message").value).toBe(
      "Someone <b>asked</b> me to pay outside the app.",
    );
    expect(statuses()).not.toContain(TEXT.sent);
  });

  it("says rate limited in the spec's words, with the support address", () => {
    expect(TEXT.errors.rate_limited).toBe(
      "Too many messages from here. Try again later or email support@johngotit.com",
    );
  });

  it("answers a send that throws as unavailable", async () => {
    send.mockRejectedValue(new Error("network"));
    await fillAll();
    await press();
    expect(alertText()).toBe(TEXT.errors.unavailable);
  });

  it("shows nothing typed outside its own field, and never as HTML", async () => {
    send.mockResolvedValue({ kind: "error", error: "unavailable" });
    await fillAll();
    await press();

    expect(container.querySelector("b")).toBeNull();
    // The page's own text, the fields left out.
    const shown = container.cloneNode(true) as HTMLElement;
    for (const field of shown.querySelectorAll("input, textarea, select")) field.remove();
    expect(shown.textContent).toContain(TEXT.errors.unavailable);
    expect(shown.textContent).not.toContain("asked");
    expect(shown.textContent).not.toContain("Ana Probe");
  });

  it("keeps the trap field out of the tab order and of autofill, and sends it as filled", async () => {
    const trap = control("support-website") as HTMLInputElement;
    expect(trap.tabIndex).toBe(-1);
    expect(trap.getAttribute("autocomplete")).toBe("off");
    expect(trap.closest('[aria-hidden="true"]')).not.toBeNull();

    await fillAll();
    await fill("support-website", "bot");
    await press();
    expect(send).toHaveBeenCalledWith(expect.objectContaining({ website: "bot" }));
  });
});
