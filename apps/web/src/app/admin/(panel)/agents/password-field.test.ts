// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  buttonIn,
  clipboard,
  described,
  find,
  KEYS,
  press,
  slowClipboard,
  type,
  TYPED,
  whereIs,
} from "./agents-test-helpers";
import { ALPHABET, GENERATED_LENGTH } from "./password";
import { PasswordField } from "./password-field";
import { createText } from "./text";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const text = createText(KEYS).passwordField;
const render = (props: Partial<Parameters<typeof PasswordField>[0]> = {}) =>
  act(async () =>
    root.render(
      createElement(PasswordField, { pending: false, error: null, press: 0, text, ...props }),
    ),
  );

beforeEach(async () => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await render();
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

const input = () => find<HTMLInputElement>(host, "input");
const eye = () => buttonIn(host, "password.show");
const copy = () => buttonIn(host, "password.copy");
const status = () => find(host, '[role="status"]');
const said = () => status().textContent;

describe("the temporary password's field (#857)", () => {
  it("is hidden, and kept from what a browser sends away or makes up", () => {
    expect(input().type).toBe("password");
    expect(input().required).toBe(true);
    // A browser's cloud spell checker is sent what it checks.
    expect(input().getAttribute("spellcheck")).toBe("false");
    expect(input().getAttribute("autocapitalize")).toBe("off");
    expect(input().getAttribute("autocorrect")).toBe("off");
    expect(find(host, `label[for="${input().id}"]`).textContent).toBe("password.label");
  });

  it("shows what is typed on its button's press, and hides it on the next", async () => {
    await type(input(), TYPED);
    expect(eye().getAttribute("aria-pressed")).toBe("false");
    expect(eye().getAttribute("aria-controls")).toBe(input().id);
    await press(eye());
    expect([input().type, eye().getAttribute("aria-pressed")]).toEqual(["text", "true"]);
    // One name that never changes, and a state that does.
    expect(eye().getAttribute("aria-label")).toBe("password.show");
    await press(eye());
    expect([input().type, input().value]).toEqual(["password", TYPED]);
  });

  it("generates one, shows it for the admin to read, and never reads it out", async () => {
    await press(buttonIn(host, "password.generate"));
    const first = input().value;
    expect(first).toHaveLength(GENERATED_LENGTH);
    expect([...first].every((character) => ALPHABET.includes(character))).toBe(true);
    expect(input().type).toBe("text");
    expect(said()).toBe("password.generated");
    expect(whereIs(first, host)).toEqual(["fields"]);
    expect(copy().hasAttribute("aria-disabled")).toBe(false);
    // Another press, another password, and the same words put in again, so they are heard.
    const words = status().firstChild;
    await press(buttonIn(host, "password.generate"));
    expect(input().value).not.toBe(first);
    expect(said()).toBe("password.generated");
    expect(status().firstChild).not.toBe(words);
    // What was said is about that one: it goes with the first change.
    await type(input(), TYPED);
    expect(said()).toBe("");
    // And about a field that shows it: it goes when the eye hides it.
    await press(buttonIn(host, "password.generate"));
    await press(eye());
    expect([input().type, said()]).toEqual(["password", ""]);
  });

  it("copies what is in it exactly, and nothing when it is empty", async () => {
    const writeText = clipboard();
    expect(copy().getAttribute("aria-disabled")).toBe("true");
    await press(copy());
    expect(writeText).not.toHaveBeenCalled();

    await type(input(), TYPED);
    expect(copy().hasAttribute("aria-disabled")).toBe(false);
    await press(copy());
    expect(writeText.mock.calls).toEqual([[TYPED]]);
    expect(said()).toBe("password.copied");
    // Copying is no reason to show it.
    expect(input().type).toBe("password");

    await type(input(), "");
    expect(copy().getAttribute("aria-disabled")).toBe("true");
  });

  it("when the browser says no, shows it and selects it for the admin to copy, each time", async () => {
    const writeText = clipboard();
    writeText.mockRejectedValue(new DOMException("no", "NotAllowedError"));
    await type(input(), TYPED);
    for (let time = 0; time < 2; time++) {
      input().setSelectionRange(0, 0);
      await press(copy());
      expect(said()).toBe("password.copyFailed");
      expect(input().type).toBe("text");
      expect([input().selectionStart, input().selectionEnd]).toEqual([0, TYPED.length]);
      expect(document.activeElement).toBe(input());
    }
  });

  it("is hidden and out of reach while it is being sent, and shown again if it was", async () => {
    await type(input(), TYPED);
    await press(eye());
    await render({ pending: true });
    expect([input().type, input().readOnly]).toEqual(["password", true]);
    expect(eye().getAttribute("aria-pressed")).toBe("false");
    await press(buttonIn(host, "password.generate"));
    expect(input().value).toBe(TYPED);
    await render();
    expect([input().type, input().readOnly]).toEqual(["text", false]);
  });

  it("what Generate writes is not what was refused, until it is refused too", async () => {
    await type(input(), "short");
    await render({ error: "too short", press: 1 });
    expect(described(input())).toEqual(["too short"]);
    await press(buttonIn(host, "password.generate"));
    expect(host.querySelector('[role="alert"]')).toBeNull();
    expect(input().hasAttribute("aria-invalid")).toBe(false);
    expect(described(input())).toEqual([]);
    await render({ error: "too short", press: 2 });
    expect(described(input())).toEqual(["too short"]);
    // A password that is typed keeps the rule in sight.
    await type(input(), "longer");
    expect(described(input())).toEqual(["too short"]);
  });

  it("says what is wrong with it right under it", async () => {
    await render({ error: "too short" });
    expect(input().getAttribute("aria-invalid")).toBe("true");
    expect(described(input())).toEqual(["too short"]);
    const line = find(host, '[role="alert"]');
    expect(line.textContent).toBe("too short");
    expect(line.previousElementSibling?.contains(input())).toBe(true);
    // Another field's is being read out: this one is read when its field is reached.
    await render({ error: "too short", quiet: true });
    expect(host.querySelector('[role="alert"]')).toBeNull();
    expect(described(input())).toEqual(["too short"]);
  });
});

describe("a copy that takes its time (#889)", () => {
  /** What the field shows and says. */
  const now = () => [
    input().type,
    input().value,
    input().selectionStart,
    input().selectionEnd,
    said(),
  ];

  it.each<[string, () => Promise<void>, string]>([
    ["typed over", () => type(input(), "another one"), ""],
    ["taken out", () => type(input(), ""), ""],
    ["generated anew", () => press(buttonIn(host, "password.generate")), "password.generated"],
  ])("says and does nothing once the password it copied is %s", async (_, replace, line) => {
    for (const end of ["copies", "refuses"] as const) {
      await type(input(), TYPED);
      const slow = slowClipboard();
      copy().focus();
      await press(copy());
      expect(slow.writeText.mock.calls).toEqual([[TYPED]]);
      await replace();
      const before = now();
      expect(said()).toBe(line);
      await slow[end]();
      expect(now()).toEqual(before);
      expect(document.activeElement).toBe(copy());
    }
  });

  it("leaves the word to the newest one, whichever ends first", async () => {
    await type(input(), TYPED);
    const slow = slowClipboard();
    copy().focus();
    for (let time = 0; time < 4; time++) await press(copy());
    for (const older of [() => slow.copies(0), () => slow.refuses(1)]) {
      await older();
      expect([input().type, said()]).toEqual(["password", ""]);
    }
    await slow.copies(3);
    expect(said()).toBe("password.copied");
    await slow.refuses(2);
    expect([input().type, said()]).toEqual(["password", "password.copied"]);
    // What was said is of that one: it goes as soon as the next is asked for.
    await press(copy());
    expect(said()).toBe("");
  });

  it("still says how it went after a press on the eye: the password is the same", async () => {
    await type(input(), TYPED);
    const slow = slowClipboard();
    await press(copy());
    await press(eye());
    await slow.copies();
    expect([input().type, said()]).toEqual(["text", "password.copied"]);
  });

  it("tells someone who has gone on to another field, and selects nothing they would type over", async () => {
    const next = document.body.appendChild(document.createElement("input"));
    await type(input(), TYPED);
    const slow = slowClipboard();
    copy().focus();
    await press(copy());
    next.focus();
    await slow.refuses();
    expect(document.activeElement).toBe(next);
    expect([input().type, said()]).toEqual(["password", "password.notCopied"]);
    next.remove();
  });
});
