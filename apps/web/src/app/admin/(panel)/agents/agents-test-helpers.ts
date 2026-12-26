/** What the tests of the team's page share. Tests only. */
import type { TFunction } from "i18next";
import { act } from "react";
import { type Mock, vi } from "vitest";

import { toastsNow } from "@/components/panel/toast-store";

import { AGENTS_PATH, type Answer, type Person, type Problem } from "./agents";
import { MARK_COOKIE, markOf } from "./mark";

/** Typed by an admin: spaces and signs included, since a password is taken exactly as it is. */
export const TYPED = " typed+probe&4821  ñ ";

/** An agent whose row is on screen, and the one under them. */
export const PERSON: Person = {
  id: "3c1e0f3a-2222-4333-8444-655566667777",
  name: "Ana Pérez",
  email: "ana.probe@example.com",
  role: "agent",
  own: false,
  active: true,
  password: "own",
  permissions: ["approve_pros", "manage_requests"],
  manageable: true,
};
export const OTHER: Person = {
  ...PERSON,
  id: "3c1e0f3a-2222-4333-8444-655566668888",
  name: "Beto Probe",
  email: "beto.probe@example.com",
};

/** Every sentence as its own key, with the room it leaves: which one shows, whatever it says. */
export const KEYS = ((key: string, room: Record<string, unknown> = {}) =>
  [key.replace("admin.agents.", ""), ...Object.values(room)].join(" ")) as unknown as TFunction;

/** The server's clock: every list that is read, and every answer, is later than the last. */
let clock = 0;
/** What the browser's requests carried at each of those times: a list hands it back. */
const marks = new Map<number, number>();
export function now(): number {
  clock += 1;
  marks.set(clock, markOf(document.cookie.split(`${MARK_COOKIE}=`)[1]));
  return clock;
}
export const markAt = (time: number): number => marks.get(time) ?? 0;

export type Act<Args extends unknown[], Done> = Mock<(...args: Args) => Promise<Answer<Done>>>;
export const ok = <Done>(done: Done): Answer<Done> => ({ done, problem: null, at: now() });
export const refusedWith = (error: Problem["error"], amount: number | null = null) =>
  ({ done: null, problem: { error, amount }, at: now() }) as const;

/** A server action held until the test answers it. */
export function held<Args extends unknown[], Done>(action: Act<Args, Done>) {
  let settle: (answer: Answer<Done>) => void = () => undefined;
  action.mockImplementationOnce(() => new Promise((resolve) => (settle = resolve)));
  return (answer: Answer<Done>) => act(async () => settle(answer));
}

/** The element `selector` finds, which has to be there. */
export function find<Found extends Element = HTMLElement>(root: ParentNode, selector: string) {
  const found = root.querySelector<Found>(selector);
  if (found === null) throw new Error(`no ${selector}`);
  return found;
}
/** The button whose name starts with `name`. */
export function buttonIn(root: ParentNode, name: string): HTMLButtonElement {
  const buttons = [...root.querySelectorAll("button")];
  const named = (button: HTMLButtonElement) =>
    (button.getAttribute("aria-label") ?? button.textContent ?? "").startsWith(name);
  const found = buttons.find(named);
  if (!found) throw new Error(`no button ${name} in ${buttons.map((b) => b.textContent).join()}`);
  return found;
}
/** A press as Edge and Chrome do it: the button takes the focus too. */
export const press = (button: HTMLElement) =>
  act(async () => {
    button.focus();
    button.click();
  });
/** The same in Safari: where the person was loses the focus, and the button does not get it. */
export const pressInSafari = (button: HTMLElement) =>
  act(async () => {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    button.click();
  });
export const escape = (from: Element) =>
  act(async () => {
    from.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  });

/**
 * Types as a browser does: the value through the element's own setter, then its events. A form
 * that kept what is typed in React's state would see it, and React would write it in the markup.
 */
export function type(input: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const { prototype } = input instanceof HTMLInputElement ? HTMLInputElement : HTMLTextAreaElement;
  return act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value")!.set!.call(input, value);
    for (const event of ["input", "change"]) {
      input.dispatchEvent(new Event(event, { bubbles: true }));
    }
  });
}

/** The text of what an element says it is described by, in that order. */
export const described = (element: Element) =>
  (element.getAttribute("aria-describedby") ?? "")
    .split(" ")
    .filter(Boolean)
    .map((id) => document.getElementById(id)?.textContent);
/**
 * Counts the forms that the browser would send by itself: a page that lets one through posts the
 * password and is left, with nothing to hand over.
 */
export function submissions() {
  const byTheBrowser = vi.fn();
  const listen = (event: Event) => {
    if (!event.defaultPrevented) byTheBrowser();
  };
  window.addEventListener("submit", listen);
  return { byTheBrowser, stop: () => window.removeEventListener("submit", listen) };
}

/**
 * The fields of a form that someone can still change, by name. One that is typed in is locked with
 * `readOnly`: `disabled` would take the focus of someone who sends the form with Enter from it.
 */
export const changeable = (form: HTMLFormElement): string[] =>
  [...form.elements].flatMap((field) => {
    if (field instanceof HTMLSelectElement) return field.disabled ? [] : [field.name];
    const typed = field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement;
    return typed && !field.readOnly ? [field.name] : [];
  });

export const alerts = (root: ParentNode) =>
  [...root.querySelectorAll('[role="alert"]')].map((node) => node.textContent);

/** Everywhere the page itself could keep `secret`: its markup, its fields, React, the browser. */
export function whereIs(secret: string, host: Element): string[] {
  const html = document.documentElement.outerHTML;
  // Markup writes some signs another way: `&` is `&amp;`.
  const written = Object.assign(document.createElement("i"), { textContent: secret }).innerHTML;
  const kept: Record<string, boolean> = {
    markup: html.includes(secret) || html.includes(written),
    fields: [...document.querySelectorAll("input, textarea")].some((field) =>
      (field as HTMLInputElement).value.includes(secret),
    ),
    react: reactHolds(secret, host),
    storage: [localStorage, sessionStorage].some((area) => JSON.stringify(area).includes(secret)),
    toasts: toastsNow().some(({ message }) => message.includes(secret)),
    // Nothing is ever written there, so anything is too much: they would spell it another way.
    cookies: document.cookie !== "",
    history:
      history.state !== null ||
      !["/", AGENTS_PATH].includes(location.href.slice(location.origin.length)),
  };
  return Object.keys(kept).filter((place) => kept[place]);
}

/** Whether React holds `secret` for `host`: in a state or a prop, now or in the tree it keeps. */
function reactHolds(secret: string, host: Element): boolean {
  const seen = new Set<unknown>();
  const queue: unknown[] = Object.entries(host)
    .filter(([key]) => key.startsWith("__react"))
    .map(([, value]) => value);
  if (queue.length === 0) throw new Error("not a React root");
  while (queue.length > 0) {
    const value = queue.pop();
    if (typeof value === "string" && value.includes(secret)) return true;
    if (!value || (typeof value !== "object" && typeof value !== "function")) continue;
    // Nodes are the page's: the markup and the fields say what is in them.
    if (seen.has(value) || value instanceof Node || value === window) continue;
    seen.add(value);
    if (value instanceof FormData || value instanceof Map || value instanceof Set) {
      queue.push(...value.values());
    }
    for (const key of Reflect.ownKeys(value)) {
      // `impl`: jsdom's own side of an object, from where the whole page can be reached.
      if (typeof key === "symbol" && key.description === "impl") continue;
      const own = Object.getOwnPropertyDescriptor(value, key);
      if (own && "value" in own) queue.push(own.value); // no getter is run: some complain
    }
  }
  return false;
}

/** The browser's clipboard: what was copied, or a browser that says no. */
export function clipboard() {
  const writeText = vi.fn<(value: string) => Promise<void>>(async () => undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  return writeText;
}

/** One that answers when the test says, each copy by its number: the first is 0. */
export function slowClipboard() {
  const asked: { yes: () => void; no: () => void }[] = [];
  const writeText = clipboard();
  writeText.mockImplementation(
    () =>
      new Promise((yes, no) =>
        asked.push({ yes, no: () => no(new DOMException("no", "NotAllowedError")) }),
      ),
  );
  return {
    writeText,
    asked,
    copies: (index = 0) => act(async () => asked[index]!.yes()),
    refuses: (index = 0) => act(async () => asked[index]!.no()),
  };
}
