// @vitest-environment jsdom
import { UnrecognizedActionError } from "next/dist/client/components/unrecognized-action-error";
import { redirect } from "next/navigation";
import { act, Component, createElement, type ReactNode } from "react";
import { createRoot, hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AMOUNT,
  type ChangeError,
  PASSWORD_FIELDS,
  type PasswordField,
  type Refusal,
} from "./change";
import { ChangeForm, type ChangeFormText } from "./change-form";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const EMAIL = "staff.probe@example.com";
const TEXT: ChangeFormText = {
  fields: {
    current_password: { label: "Current", show: "Show current" },
    new_password: { label: "New", show: "Show new" },
    repeat_password: { label: "Repeat", show: "Show repeated" },
  },
  submit: "Save",
  submitting: "Saving…",
  errors: {
    current_missing: "current missing",
    new_missing: "new missing",
    mismatch: "not the same",
    wrong_or_expired: "wrong or expired",
    same: "same as before",
    too_short: `at least ${AMOUNT}`,
    too_long: `up to ${AMOUNT}`,
    not_accepted: "not accepted",
    rate_limited_in: `in ${AMOUNT} min`,
    rate_limited: "later",
    unavailable: "could not save",
    unconfirmed: "may be saved",
  },
};
const TYPED: Record<PasswordField, string> = {
  current_password: "temporary-probe-4821",
  new_password: "chosen-probe-7730",
  repeat_password: "chosen-probe-7730",
};
const NONE: Record<PasswordField, string> = {
  current_password: "",
  new_password: "",
  repeat_password: "",
};

type Action = (form: FormData) => Promise<Refusal>;
const action = vi.fn<Action>();
/** What the page's error screen or Next's router was handed. */
const caught = vi.fn<(error: unknown) => void>();

class Boundary extends Component<{ children?: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError = () => ({ failed: true });
  override componentDidCatch(error: unknown): void {
    caught(error);
  }
  override render(): ReactNode {
    return this.state.failed ? "another page" : this.props.children;
  }
}

let host: HTMLDivElement;
let root: Root;

const tree = (text = TEXT) =>
  createElement(Boundary, null, createElement(ChangeForm, { action, email: EMAIL, text }));
const render = (text = TEXT) => act(async () => root.render(tree(text)));

beforeEach(async () => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await render();
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  action.mockReset();
  caught.mockReset();
  vi.restoreAllMocks();
});

const field = (name: PasswordField) => host.querySelector<HTMLInputElement>(`#${name}`)!;
const eye = (name: PasswordField) =>
  host.querySelector<HTMLButtonElement>(`button[aria-controls="${name}"]`)!;
const save = () => host.querySelector<HTMLButtonElement>('button[type="submit"]')!;
const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((node) => node.textContent);
const status = () => host.querySelector('[role="status"]')?.textContent;
const values = () => Object.fromEntries(PASSWORD_FIELDS.map((name) => [name, field(name).value]));
const types = () => PASSWORD_FIELDS.map((name) => field(name).type);
/**
 * Types as a browser does: the value through the element's own setter, then its events. A form
 * that kept what is typed in React's state would see it, and React would write it in the markup.
 */
const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
const type = (typed: Partial<Record<PasswordField, string>>) =>
  act(async () => {
    for (const name of PASSWORD_FIELDS) {
      if (typed[name] === undefined) continue;
      setValue.call(field(name), typed[name]);
      for (const event of ["input", "change"]) {
        field(name).dispatchEvent(new Event(event, { bubbles: true }));
      }
    }
  });
const press = (button: HTMLButtonElement) => act(async () => button.click());

/** The action, held until the test answers it. */
function holding(): { answer: (refusal: Refusal) => Promise<void> } {
  let settle: (refusal: Refusal) => void = () => undefined;
  action.mockImplementationOnce(() => new Promise((resolve) => (settle = resolve)));
  return { answer: (refusal) => act(async () => settle(refusal)) };
}

/** Types all three, sends them, and has the server answer. */
async function answered(error: ChangeError, amount: number | null = null): Promise<void> {
  await type(TYPED);
  action.mockResolvedValueOnce({ error, amount });
  await press(save());
}

describe("the fields", () => {
  it("are three hidden passwords, each with what a password manager goes by", () => {
    expect(
      PASSWORD_FIELDS.map((name) => {
        const input = field(name);
        return [
          host.querySelector(`label[for="${name}"]`)?.textContent,
          input.name,
          input.type,
          input.autocomplete,
          input.required,
        ];
      }),
    ).toEqual([
      ["Current", "current_password", "password", "current-password", true],
      ["New", "new_password", "password", "new-password", true],
      ["Repeat", "repeat_password", "password", "new-password", true],
    ]);
    for (const name of PASSWORD_FIELDS) {
      // A browser's cloud spell checker is sent what it checks.
      expect(field(name).getAttribute("spellcheck")).toBe("false");
      expect(field(name).getAttribute("autocapitalize")).toBe("off");
    }
    // Whose password it is, for the password manager: out of sight, and never sent.
    const account = host.querySelector<HTMLInputElement>('input[autocomplete="username"]')!;
    expect([account.value, account.hidden, account.name]).toEqual([EMAIL, true, ""]);
  });

  it("each one shows what is typed on its own button's press, and hides it on the next", async () => {
    await type(TYPED);
    await press(eye("new_password"));

    expect(types()).toEqual(["password", "text", "password"]);
    // One name that never changes, and a state that does.
    expect(eye("new_password").getAttribute("aria-label")).toBe("Show new");
    expect(eye("new_password").getAttribute("aria-pressed")).toBe("true");
    expect(eye("current_password").getAttribute("aria-pressed")).toBe("false");
    expect(eye("new_password").type).toBe("button");

    await press(eye("new_password"));
    expect(field("new_password").type).toBe("password");
    expect(eye("new_password").getAttribute("aria-label")).toBe("Show new");
    expect(eye("new_password").getAttribute("aria-pressed")).toBe("false");
    expect(values()).toEqual(TYPED);
    expect(action).not.toHaveBeenCalled();
  });

  it("ask the browser to keep no copy of what is shown, to restore the tab with", async () => {
    // Without it Edge writes a shown password to its profile, in clear (measured on this form).
    // jsdom has no profile: what is held here is the attribute that stops it.
    expect(host.querySelector("form")!.getAttribute("autocomplete")).toBe("off");
    await type(TYPED);
    await press(eye("new_password"));
    expect(field("new_password").type).toBe("text");
    expect(host.querySelector("form")!.getAttribute("autocomplete")).toBe("off");
  });

  it("are all hidden again when they are sent, and stay so after a refusal", async () => {
    await type(TYPED);
    for (const name of PASSWORD_FIELDS) await press(eye(name));
    expect(types()).toEqual(["text", "text", "text"]);
    const held = holding();
    await press(save());

    expect(types()).toEqual(["password", "password", "password"]);
    await held.answer({ error: "same", amount: null });
    expect(types()).toEqual(["password", "password", "password"]);
  });
});

describe("before anything is sent", () => {
  it.each<[string, Partial<Record<PasswordField, string>>, string, PasswordField]>([
    ["nothing typed", {}, "current missing", "current_password"],
    ["only the current one", { current_password: "x" }, "new missing", "new_password"],
    [
      "two new ones that differ",
      { ...TYPED, repeat_password: "chosen-probe-7731" },
      "not the same",
      "repeat_password",
    ],
  ])("%s: it says so at the field, and keeps what was typed", async (_, typed, said, about) => {
    await type(typed);
    await press(save());

    expect(action).not.toHaveBeenCalled();
    expect(alerts()).toEqual([said]);
    expect(document.activeElement).toBe(field(about));
    expect(field(about).getAttribute("aria-invalid")).toBe("true");
    const description = field(about).getAttribute("aria-describedby");
    expect(document.getElementById(description ?? "")?.textContent).toBe(said);
    for (const name of PASSWORD_FIELDS) {
      if (name !== about) expect(field(name).hasAttribute("aria-invalid"), name).toBe(false);
    }
    expect(values()).toEqual({ ...NONE, ...typed });
  });

  it("in the server's HTML every press waits for the script, and what is typed meanwhile stays", async () => {
    const early = document.createElement("div");
    early.innerHTML = renderToString(tree());
    document.body.append(early);
    const buttons = [...early.querySelectorAll("button")];
    expect(buttons).toHaveLength(4);
    // Its only submit is out of use, so Enter in a field sends nothing either.
    expect(buttons.every((button) => button.disabled)).toBe(true);
    expect(early.querySelector("form")?.getAttribute("method")).toBe("post");

    const input = early.querySelector<HTMLInputElement>("#new_password")!;
    input.value = TYPED.new_password;
    const warned = vi.spyOn(console, "error");
    const page = await act(async () => hydrateRoot(early, tree()));
    expect(buttons.some((button) => button.disabled)).toBe(false);
    expect(input.isConnected && input.value).toBe(TYPED.new_password);
    expect(warned).not.toHaveBeenCalled();
    await act(async () => page.unmount());
    early.remove();
  });
});

describe("sending", () => {
  it("sends the three fields once, however often it is pressed, and says it is saving", async () => {
    await type(TYPED);
    const held = holding();
    await press(save());

    expect(save().textContent).toBe("Saving…");
    expect(status()).toBe("Saving…");
    // Out of use without losing the focus: never `disabled`.
    expect(save().getAttribute("aria-disabled")).toBe("true");
    expect(save().disabled).toBe(false);
    await press(save());
    await press(save());
    expect(action).toHaveBeenCalledTimes(1);
    expect(Object.fromEntries(action.mock.calls[0]![0])).toEqual(TYPED);

    await held.answer({ error: "unavailable", amount: null });
    expect(save().textContent).toBe("Save");
    expect(save().hasAttribute("aria-disabled")).toBe(false);
    expect(status()).toBe("");
    // And it can be sent again, with what is still there.
    action.mockResolvedValueOnce({ error: "unavailable", amount: null });
    await press(save());
    expect(Object.fromEntries(action.mock.calls[1]![0])).toEqual(TYPED);
  });

  it("follows an answer that is another page: no error is said on the way", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    await type(TYPED);
    action.mockImplementationOnce(async () => redirect("/admin"));
    await press(save());

    expect(caught).toHaveBeenCalledTimes(1);
    expect(String((caught.mock.calls[0]![0] as { digest?: string }).digest)).toContain("/admin");
    expect(host.textContent).toBe("another page");
  });

  it("a request that never comes back is never said as not saved, and what was typed stays", async () => {
    await type(TYPED);
    action.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(save());

    expect(alerts()).toEqual(["may be saved"]);
    expect(values()).toEqual(TYPED);
    expect(caught).not.toHaveBeenCalled();
    expect(save().hasAttribute("aria-disabled")).toBe(false);
  });

  it("after a change that may have been saved, an API still down never makes it not saved", async () => {
    await answered("unconfirmed");
    await answered("unavailable");
    expect(alerts()).toEqual(["may be saved"]);
    // A problem seen here, before anything is sent, does not settle it.
    await type({ repeat_password: "something else" });
    await press(save());
    expect(alerts()).toEqual(["not the same"]);
    await answered("unavailable");
    expect(alerts()).toEqual(["may be saved"]);
    // An answer does: the session is alive, so nothing was saved until now.
    await answered("same");
    await answered("unavailable");
    expect(alerts()).toEqual(["could not save"]);
  });

  it("a page older than the deploy that answers goes to the error screen", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    await type(TYPED);
    const unknown = new UnrecognizedActionError("Server Action was not found on the server.");
    action.mockRejectedValueOnce(unknown);
    await press(save());

    expect(caught.mock.calls).toEqual([[unknown]]);
    expect(host.textContent).toBe("another page");
  });
});

describe("the form in two tabs of one browser (#887)", () => {
  let second: Root;
  let other: HTMLDivElement;
  let leave: () => void = () => undefined;
  const save2 = () => other.querySelector<HTMLButtonElement>('button[type="submit"]')!;

  beforeEach(async () => {
    // As a browser has it: one holder at a time, in the order they asked, whatever comes of it.
    let last: Promise<unknown> = Promise.resolve();
    const request = (name: string, send: () => Promise<unknown>) => {
      expect(name).toBe("jfi-change-password");
      const turn = last.then(send, send);
      last = turn;
      return turn;
    };
    Object.defineProperty(navigator, "locks", { value: { request }, configurable: true });

    other = document.createElement("div");
    document.body.append(other);
    second = createRoot(other);
    await act(async () => second.render(tree()));
    await type(TYPED);
    for (const name of PASSWORD_FIELDS) {
      other.querySelector<HTMLInputElement>(`#${name}`)!.value = `${TYPED[name]}-2`;
    }
  });
  afterEach(async () => {
    Reflect.deleteProperty(navigator, "locks");
    // React ends no transition while another one is out: a test that fails here keeps to itself.
    await act(async () => leave());
    await act(async () => second.unmount());
    other.remove();
  });

  it("the second press leaves once the first is answered, with the session it brought", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const answers = new Promise<void>((resolve) => (leave = resolve));
    action.mockImplementationOnce(async () => {
      await answers;
      return redirect("/admin");
    });
    action.mockImplementationOnce(async () => redirect("/admin"));
    await press(save());
    await press(save2());
    expect(action).toHaveBeenCalledTimes(1);
    expect([save().textContent, save2().textContent]).toEqual(["Saving…", "Saving…"]);

    await act(async () => leave());
    expect(action).toHaveBeenCalledTimes(2);
    expect(action.mock.calls[1]![0].get("new_password")).toBe(`${TYPED.new_password}-2`);
    // Both go where their answer says: the panel.
    expect([host.textContent, other.textContent]).toEqual(["another page", "another page"]);
    expect(caught).toHaveBeenCalledTimes(2);
  });

  it("waits for nothing once a try is refused, or never answered", async () => {
    action.mockResolvedValueOnce({ error: "same", amount: null });
    await press(save());
    expect(alerts()).toEqual(["same as before"]);
    action.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(save2());
    expect(other.querySelector('[role="alert"]')?.textContent).toBe("may be saved");
    action.mockResolvedValueOnce({ error: "too_short", amount: 14 });
    await press(save());
    expect(alerts()).toEqual(["at least 14"]);
    expect(action).toHaveBeenCalledTimes(3);
  });
});

describe("a refusal", () => {
  it.each<[ChangeError, number | null, string, PasswordField | null]>([
    ["same", null, "same as before", "new_password"],
    ["too_short", 14, "at least 14", "new_password"],
    ["too_long", 128, "up to 128", "new_password"],
    ["mismatch", null, "not the same", "repeat_password"],
    ["not_accepted", null, "not accepted", null],
    ["unavailable", null, "could not save", null],
    ["unconfirmed", null, "may be saved", null],
  ])("%s keeps everything that was typed", async (error, amount, said, about) => {
    await answered(error, amount);

    expect(alerts()).toEqual([said]);
    expect(values()).toEqual(TYPED);
    expect(host.querySelectorAll("[aria-invalid]")).toHaveLength(about === null ? 0 : 1);
    if (about !== null) expect(document.activeElement).toBe(field(about));
  });

  it("a wrong or expired current password empties that field alone, ready for another", async () => {
    await answered("wrong_or_expired");

    expect(alerts()).toEqual(["wrong or expired"]);
    expect(values()).toEqual({ ...TYPED, current_password: "" });
    expect(document.activeElement).toBe(field("current_password"));
    expect(field("current_password").getAttribute("aria-invalid")).toBe("true");
  });

  it.each<[ChangeError, number | null, string]>([
    ["rate_limited_in", 3, "in 3 min"],
    ["rate_limited", null, "later"],
  ])("too many tries (%s) empties all three", async (error, amount, said) => {
    await answered(error, amount);

    expect(alerts()).toEqual([said]);
    expect(values()).toEqual(NONE);
  });

  it("is gone once the next try leaves, and once a later problem is put right", async () => {
    await answered("same");
    await type({ repeat_password: "something else" });
    await press(save());
    expect(alerts()).toEqual(["not the same"]); // one sentence at a time, the latest

    await type({ repeat_password: TYPED.new_password });
    const held = holding();
    await press(save());
    expect(alerts()).toEqual([]);
    expect(host.querySelectorAll("[aria-invalid]")).toHaveLength(0);
    await held.answer({ error: "same", amount: null });
    expect(alerts()).toEqual(["same as before"]);
  });

  it("the page read again around the form takes nothing away", async () => {
    await answered("too_short", 14);
    await render({ ...TEXT, submit: "Guardar" });

    expect(save().textContent).toBe("Guardar");
    expect(values()).toEqual(TYPED);
    expect(alerts()).toEqual(["at least 14"]);
  });
});

describe("what was typed", () => {
  it("is never in the markup, nor in the console: not typed, shown, sent or refused", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation(() => undefined),
    );
    const secrets = [TYPED.current_password, TYPED.new_password];
    const unseen = (when: string) => {
      for (const secret of secrets) {
        expect(document.documentElement.outerHTML, when).not.toContain(secret);
      }
    };
    await type(TYPED);
    unseen("typed");
    for (const name of PASSWORD_FIELDS) await press(eye(name));
    unseen("shown");
    for (const error of Object.keys(TEXT.errors) as ChangeError[]) {
      await answered(error, 12);
      unseen(error);
    }
    await type(TYPED);
    action.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press(save());
    unseen("lost");
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });
});
