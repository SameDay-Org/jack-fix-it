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
  pressInSafari,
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
  document.body.replaceChildren();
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
    // It is still so when the eye hides it, and goes with the first change.
    await press(eye());
    expect([input().type, said()]).toEqual(["password", "password.generated"]);
    await type(input(), TYPED);
    expect(said()).toBe("");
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

    // Nor is it still said of what is there now.
    await type(input(), "another one");
    expect(said()).toBe("");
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

  it("does the same in a browser that has no clipboard for it", async () => {
    Reflect.deleteProperty(navigator, "clipboard");
    await type(input(), TYPED);
    await press(copy());
    expect([input().type, said()]).toEqual(["text", "password.copyFailed"]);
    expect([input().selectionStart, input().selectionEnd]).toEqual([0, TYPED.length]);
  });

  it.each([
    ["shown", "text"],
    ["hidden", "password"],
  ])("is hidden and out of reach while it is being sent, then %s as it was", async (_, was) => {
    await type(input(), TYPED);
    if (was === "text") await press(eye());
    expect(eye().hasAttribute("aria-disabled")).toBe(false);
    await render({ pending: true });
    expect([input().type, input().readOnly]).toEqual(["password", true]);
    expect(eye().getAttribute("aria-pressed")).toBe("false");
    // Nothing that is pressed meanwhile shows then, nor when the answer is in.
    for (const button of [eye(), buttonIn(host, "password.generate")]) {
      expect(button.getAttribute("aria-disabled")).toBe("true");
      await press(button);
    }
    expect(said()).toBe("");
    clipboard().mockRejectedValue(new DOMException("no", "NotAllowedError"));
    await press(copy());
    expect([input().type, input().value, said()]).toEqual([
      "password",
      TYPED,
      "password.copyFailed",
    ]);
    expect(document.activeElement).toBe(copy());
    await render();
    expect([input().type, input().readOnly]).toEqual([was, false]);
  });

  it("locked but not under way, it can be shown and copied, and nothing writes in it (#887)", async () => {
    await type(input(), TYPED);
    await render({ locked: true });
    expect(input().readOnly).toBe(true);
    const generate = buttonIn(host, "password.generate");
    expect(generate.getAttribute("aria-disabled")).toBe("true");
    await press(generate);
    expect([input().type, input().value, said()]).toEqual(["password", TYPED, ""]);
    for (const shown of ["text", "password"]) {
      expect(eye().hasAttribute("aria-disabled")).toBe(false);
      await press(eye());
      expect(input().type).toBe(shown);
    }
    // A browser that won't copy it gets it shown and selected, as ever.
    clipboard().mockRejectedValue(new DOMException("no", "NotAllowedError"));
    await press(copy());
    expect([input().type, said()]).toEqual(["text", "password.copyFailed"]);
    expect([input().selectionStart, input().selectionEnd]).toEqual([0, TYPED.length]);
    await render();
    expect(input().readOnly).toBe(false);
    expect(generate.hasAttribute("aria-disabled")).toBe(false);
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
  /** What the field shows and says, and where the person is. */
  const now = () => [
    input().type,
    input().value,
    input().selectionStart,
    input().selectionEnd,
    said(),
    document.activeElement,
  ];

  it.each<[string, () => Promise<void>, string]>([
    ["typed over", () => type(input(), "another one"), ""],
    ["taken out", () => type(input(), ""), ""],
    ["generated anew", () => press(buttonIn(host, "password.generate")), "password.generated"],
  ])("says and does nothing once the password it copied is %s", async (_, replace, line) => {
    for (const end of ["copies", "refuses"] as const) {
      await type(input(), TYPED);
      const slow = slowClipboard();
      await press(copy());
      expect(slow.writeText.mock.calls).toEqual([[TYPED]]);
      await replace();
      const before = now();
      expect(said()).toBe(line);
      await slow[end]();
      expect(now()).toEqual(before);
    }
  });

  it("leaves the word to the newest one, whichever ends first", async () => {
    await type(input(), TYPED);
    const slow = slowClipboard();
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

  it.each([
    ["on the button", press],
    ["with the focus nowhere, as Safari leaves it", pressInSafari],
  ])("shows it and selects it for someone who waits %s, however late", async (_, pressed) => {
    await type(input(), TYPED);
    const slow = slowClipboard();
    await pressed(copy());
    const reached: string[] = [];
    for (const event of ["focus", "select"]) {
      input().addEventListener(event, () => reached.push(input().type), { once: true });
    }
    await slow.refuses();
    expect(now()).toEqual(["text", TYPED, 0, TYPED.length, "password.copyFailed", input()]);
    // It shows first: nothing can be copied from a hidden field. jsdom sends `select` from a timer,
    // which can end after `act` does.
    await vi.waitFor(() => expect(reached).toEqual(["text", "text"]));
  });

  it("leaves someone who has clicked on some text of the page there", async () => {
    await type(input(), TYPED);
    const slow = slowClipboard();
    await press(copy());
    copy().blur();
    await slow.refuses();
    expect([input().type, said()]).toEqual(["password", "password.copyFailed"]);
    expect(document.activeElement).toBe(document.body);
  });

  it("goes by what the field is when the answer comes, not by what it was at the press", async () => {
    await type(input(), TYPED);
    const slow = slowClipboard();
    await press(copy());
    await render({ pending: true });
    await slow.refuses(0);
    expect([input().type, document.activeElement]).toEqual(["password", copy()]);

    await press(copy());
    await render();
    expect(input().type).toBe("password");
    await slow.refuses(1);
    expect(now()).toEqual(["text", TYPED, 0, TYPED.length, "password.copyFailed", input()]);
  });

  it.each([
    ["copies", "password.copied"],
    ["refuses", "password.copyFailed"],
  ] as const)("that ends in '%s' leaves someone who pressed the eye there", async (end, line) => {
    await type(input(), TYPED);
    const slow = slowClipboard();
    await press(eye());
    await press(copy());
    await press(eye()); // hidden again: a refusal does not show what they have just hidden
    const [, value, from, to] = now();
    await slow[end]();
    expect(now()).toEqual(["password", value, from, to, line, eye()]);
  });

  it("leaves someone in another field there in Safari too", async () => {
    const next = document.body.appendChild(document.createElement("input"));
    await type(input(), TYPED);
    const slow = slowClipboard();
    await pressInSafari(copy());
    next.focus();
    await slow.refuses();
    expect(document.activeElement).toBe(next);
    expect([input().type, said()]).toEqual(["password", "password.copyFailed"]);
  });

  it("selects at once, so someone who goes on right after it is not taken back", async () => {
    const next = document.body.appendChild(document.createElement("input"));
    await type(input(), TYPED);
    const slow = slowClipboard();
    await press(copy());
    const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    env.IS_REACT_ACT_ENVIRONMENT = false; // React's own time: `act` leaves no moment in between
    try {
      slow.asked[0]!.no();
      for (let turn = 0; turn < 5; turn++) await Promise.resolve();
      expect(document.activeElement).toBe(input());
      next.focus();
      await new Promise((resolve) => setTimeout(resolve, 30));
      expect(document.activeElement).toBe(next);
    } finally {
      env.IS_REACT_ACT_ENVIRONMENT = true;
    }
  });
});
