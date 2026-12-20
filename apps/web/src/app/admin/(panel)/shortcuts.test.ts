// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const router = vi.hoisted(() => ({ push: vi.fn<(href: string) => void | Promise<void>>() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/admin/queue",
  useRouter: () => router,
}));

import { element } from "@/lib/test-helpers";

import { KEYS_COOKIE } from "./keys";
import { progressPhase, PROGRESS_DELAY_MS } from "./nav-progress";
import { ShellFrame } from "./shell-frame";
import {
  CHORD_MS,
  HelpButton,
  isTyping,
  shortcutFor,
  Shortcuts,
  ShortcutSwitch,
  type ShortcutRoute,
  type ShortcutsText,
} from "./shortcuts";

const ROUTES: ShortcutRoute[] = [
  { key: "h", href: "/admin", label: "Go to Home" },
  { key: "q", href: "/admin/queue", label: "Go to Queue" },
  { key: "f", href: "/admin/followups", label: "Go to Follow-ups" },
  { key: "p", href: "/admin/pros", label: "Go to Pros" },
  { key: "s", href: "/admin/support", label: "Go to Support" },
  { key: "d", href: "/admin/disputes", label: "Go to Disputes" },
  { key: "k", href: "/admin/kpis", label: "Go to KPIs" },
];
const TEXT: ShortcutsText = {
  title: "Keyboard shortcuts",
  close: "Close",
  help: "Show this list",
  then: "then",
  toggle: {
    label: "Keyboard shortcuts",
    on: "On",
    off: "Off",
    onHint: "On: g then a letter opens a section.",
    offHint: "Off: letter keys do nothing in the panel.",
  },
};

type Press = Partial<Pick<KeyboardEvent, "ctrlKey" | "metaKey" | "altKey" | "repeat">>;
const key = (value: string, target: EventTarget | null = document.body, extra: Press = {}) => ({
  key: value,
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  repeat: false,
  target,
  ...extra,
});

describe("shortcutFor", () => {
  it("arms the chord on g and opens the list on ?", () => {
    expect(shortcutFor(key("g"), false, ROUTES)).toEqual({ kind: "leader" });
    expect(shortcutFor(key("G"), false, ROUTES)).toEqual({ kind: "leader" });
    expect(shortcutFor(key("?"), false, ROUTES)).toEqual({ kind: "help" });
  });

  it.each(ROUTES)("after g, $key opens $href", ({ key: letter, href }) => {
    expect(shortcutFor(key(letter), true, ROUTES)).toEqual({ kind: "go", href });
    // The letter alone is just a letter.
    expect(shortcutFor(key(letter), false, ROUTES)).toBeNull();
  });

  it("drops a chord whose second key is no section", () => {
    expect(shortcutFor(key("x"), true, ROUTES)).toBeNull();
    expect(shortcutFor(key("g"), true, ROUTES)).toBeNull();
  });

  it.each(["ctrlKey", "metaKey", "altKey", "repeat"] as const)(
    "leaves the browser's own shortcuts and a held key alone (%s)",
    (flag) => {
      expect(shortcutFor(key("g", document.body, { [flag]: true }), false, ROUTES)).toBeNull();
      expect(shortcutFor(key("q", document.body, { [flag]: true }), true, ROUTES)).toBeNull();
    },
  );

  it.each(["input", "textarea", "select"])("is silent while typing in a %s", (tag) => {
    const field = document.createElement(tag);
    expect(isTyping(field)).toBe(true);
    expect(shortcutFor(key("g", field), false, ROUTES)).toBeNull();
    expect(shortcutFor(key("q", field), true, ROUTES)).toBeNull();
    expect(shortcutFor(key("?", field), false, ROUTES)).toBeNull();
  });

  it("is silent in an editable region, and works from a button or a link", () => {
    const editable = document.createElement("div");
    // jsdom has no layout, so it does not compute isContentEditable from the attribute.
    Object.defineProperty(editable, "isContentEditable", { value: true });
    expect(isTyping(editable)).toBe(true);
    expect(isTyping(document.createElement("button"))).toBe(false);
    expect(isTyping(document.createElement("a"))).toBe(false);
    expect(isTyping(null)).toBe(false);
  });
});

describe("Shortcuts", () => {
  let root: Root;
  let container: HTMLDivElement;
  const showModal = vi.fn(function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  });
  // As a browser does: closing tells whoever listens.
  const close = vi.fn(function (this: HTMLDialogElement) {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  });

  /** The shell as the layout builds it: the top bar's button, the menu's switch, the list. */
  const frame = (routes = ROUTES, shortcuts = true, initialKeys = true) =>
    element(
      ShellFrame,
      { initialRail: false, initialKeys, lang: "en", className: "frame" },
      createElement(HelpButton, { key: "h", label: "Keyboard shortcuts" }),
      createElement(
        "div",
        { key: "m", className: "menu" },
        createElement(ShortcutSwitch, { text: TEXT.toggle }),
      ),
      shortcuts ? createElement(Shortcuts, { key: "s", routes, text: TEXT }) : null,
      createElement("textarea", { key: "t", "aria-label": "Note" }),
      createElement("input", { key: "i", "aria-label": "Request code" }),
      createElement("select", { key: "c", "aria-label": "Category" }),
      createElement("div", { key: "e", contentEditable: true, "aria-label": "Reply" }),
    );
  const chord = () => container.querySelector<HTMLElement>("[data-panel]")?.dataset.chord;
  const list = () => container.querySelector<HTMLDialogElement>("dialog");
  const menuSwitch = () => container.querySelector<HTMLButtonElement>(".menu [role=switch]");
  const listSwitch = () => list()?.querySelector<HTMLButtonElement>("[role=switch]") ?? null;
  const helpButton = () => container.querySelector<HTMLButtonElement>("[data-help-open]");
  async function press(value: string, target: Element = document.body): Promise<KeyboardEvent> {
    const event = new KeyboardEvent("keydown", { key: value, bubbles: true, cancelable: true });
    await act(async () => {
      target.dispatchEvent(event);
    });
    return event;
  }

  beforeEach(async () => {
    vi.useFakeTimers();
    vi.stubGlobal("matchMedia", () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }));
    // jsdom's dialog has no modal methods.
    HTMLDialogElement.prototype.showModal = showModal;
    HTMLDialogElement.prototype.close = close;
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    await act(async () => root.render(frame()));
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.advanceTimersByTime(60_000); // the bar back to rest
    vi.resetAllMocks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("g then a section's key goes there, and the bar runs until the navigation settles", async () => {
    // The navigation stays on its way until the test lets it arrive.
    let arrive = (): void => {};
    router.push.mockImplementation(() => new Promise<void>((resolve) => (arrive = resolve)));
    await press("g");
    expect(chord()).toBe("on");
    const second = await press("p");
    expect(router.push).toHaveBeenCalledExactlyOnceWith("/admin/pros");
    expect(second.defaultPrevented).toBe(true);
    expect(chord()).toBe("off");
    await act(async () => vi.advanceTimersByTime(PROGRESS_DELAY_MS));
    expect(progressPhase()).toBe("loading");

    await act(async () => arrive());
    expect(progressPhase()).toBe("done");
  });

  // The address does not change, so nothing but the navigation's own end can stop the bar.
  it("does not leave the bar on for a chord to the page already open", async () => {
    await press("g");
    await press("q");
    expect(router.push).toHaveBeenCalledExactlyOnceWith("/admin/queue");
    await act(async () => vi.advanceTimersByTime(PROGRESS_DELAY_MS));
    expect(progressPhase()).toBe("idle");
    await act(async () => vi.advanceTimersByTime(5_000));
    expect(progressPhase()).toBe("idle");
  });

  // The layout is rendered again whenever a page reads its data again (the queue, every 30 s).
  it("keeps a chord when the layout is rendered again between its two keys", async () => {
    await press("g");
    await act(async () => root.render(frame(ROUTES.map((route) => ({ ...route })))));
    expect(chord()).toBe("on");
    await press("p");
    expect(router.push).toHaveBeenCalledExactlyOnceWith("/admin/pros");
  });

  it("goes by the routes it was last given", async () => {
    const moved = ROUTES.map((route) =>
      route.key === "p" ? { ...route, href: "/admin/professionals" } : route,
    );
    await act(async () => root.render(frame(moved)));
    await press("g");
    await press("p");
    expect(router.push).toHaveBeenCalledExactlyOnceWith("/admin/professionals");
  });

  it("puts the hints out when it leaves the page with g pressed", async () => {
    await press("g");
    expect(chord()).toBe("on");
    await act(async () => root.render(frame(ROUTES, false)));
    expect(chord()).toBe("off");
    await press("p");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("forgets g after CHORD_MS", async () => {
    await press("g");
    await act(async () => vi.advanceTimersByTime(CHORD_MS - 1));
    expect(chord()).toBe("on");
    await act(async () => vi.advanceTimersByTime(1));
    expect(chord()).toBe("off");
    await press("p");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("forgets g after any other key", async () => {
    await press("g");
    await press("x");
    expect(chord()).toBe("off");
    await press("p");
    expect(router.push).not.toHaveBeenCalled();
  });

  it.each(["textarea", "input"])("never fires while typing in a %s", async (tag) => {
    const field = container.querySelector<HTMLElement>(tag);
    if (!field) throw new Error(`no ${tag}`);
    const first = await press("g", field);
    const second = await press("p", field);
    await press("?", field);
    expect(router.push).not.toHaveBeenCalled();
    expect(showModal).not.toHaveBeenCalled();
    expect(chord()).toBe("off");
    // The keys still type.
    expect(first.defaultPrevented).toBe(false);
    expect(second.defaultPrevented).toBe(false);
  });

  it("g typed in a field does not arm a chord for the next key outside it", async () => {
    await press("g", container.querySelector("textarea") ?? undefined);
    await press("p");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("? opens the list of shortcuts as a modal dialog, and ? again closes it", async () => {
    await press("?");
    expect(showModal).toHaveBeenCalledOnce();
    await press("?");
    expect(close).toHaveBeenCalledOnce();
  });

  it("moves nothing behind the open list", async () => {
    await press("?");
    await press("g");
    expect(chord()).toBe("off");
    await press("p");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("lists every section's chord and its own key", () => {
    const dialog = list();
    expect(dialog?.getAttribute("aria-labelledby")).toBe("panel-shortcuts-title");
    expect(dialog?.querySelector("#panel-shortcuts-title")?.textContent).toBe("Keyboard shortcuts");
    const rows = [...(dialog?.querySelectorAll("dl > div") ?? [])].map((row) => row.textContent);
    expect(rows).toEqual([
      ...ROUTES.map((route) => `${route.label}gthen${route.key}`),
      "Show this list?",
    ]);
  });

  it("opens from the top bar's button, which is named, and closes from its own", async () => {
    expect(helpButton()?.getAttribute("aria-label")).toBe("Keyboard shortcuts");
    expect(helpButton()?.getAttribute("aria-haspopup")).toBe("dialog");
    await act(async () => helpButton()?.click());
    expect(showModal).toHaveBeenCalledOnce();
    expect(list()?.open).toBe(true);
    await act(async () =>
      list()?.querySelector<HTMLButtonElement>('[aria-label="Close"]')?.click(),
    );
    expect(close).toHaveBeenCalledOnce();
    expect(list()?.open).toBe(false);
  });

  // Escape closes a modal dialog in the browser, with no word to React but the close event.
  it("opens again after the browser closed it by itself", async () => {
    await act(async () => helpButton()?.click());
    await act(async () => list()?.close());
    expect(list()?.open).toBe(false);
    await act(async () => helpButton()?.click());
    expect(showModal).toHaveBeenCalledTimes(2);
    expect(list()?.open).toBe(true);
  });

  describe("the switch (WCAG 2.1.4: character-key shortcuts can be turned off)", () => {
    it("is a switch that is on at first, with its state in words and what it means", () => {
      for (const control of [menuSwitch(), listSwitch()]) {
        expect(control?.getAttribute("aria-checked")).toBe("true");
        expect(control?.textContent).toBe("Keyboard shortcutsOn");
        const hint = document.getElementById(control?.getAttribute("aria-describedby") ?? "");
        expect(hint?.getAttribute("role")).toBe("status");
        expect(hint?.textContent).toBe("On: g then a letter opens a section.");
      }
    });

    it("off: no chord fires, the list does not open, and no key is kept from the page", async () => {
      await act(async () => menuSwitch()?.click());
      expect(container.querySelector<HTMLElement>("[data-panel]")?.dataset.keys).toBe("off");

      const leader = await press("g");
      expect(chord()).toBe("off");
      const section = await press("p");
      expect(router.push).not.toHaveBeenCalled();
      const help = await press("?");
      expect(showModal).not.toHaveBeenCalled();
      expect(list()?.open).toBe(false);
      for (const event of [leader, section, help]) expect(event.defaultPrevented).toBe(false);
      await act(async () => vi.advanceTimersByTime(PROGRESS_DELAY_MS));
      expect(progressPhase()).toBe("idle");
    });

    it("off counts from the very next key: a chord already begun goes nowhere", async () => {
      await press("g");
      expect(chord()).toBe("on");
      await act(async () => menuSwitch()?.click());
      expect(chord()).toBe("off");
      const section = await press("p");
      expect(router.push).not.toHaveBeenCalled();
      expect(section.defaultPrevented).toBe(false);
    });

    it("says its new state: on both switches, in words, and in the sentence a screen reader hears", async () => {
      await act(async () => menuSwitch()?.click());
      for (const control of [menuSwitch(), listSwitch()]) {
        expect(control?.getAttribute("aria-checked")).toBe("false");
        expect(control?.textContent).toBe("Keyboard shortcutsOff");
        const hint = document.getElementById(control?.getAttribute("aria-describedby") ?? "");
        expect(hint?.textContent).toBe("Off: letter keys do nothing in the panel.");
      }
      // The list stays readable (what the switch would bring back), marked as off.
      expect(list()?.querySelector("dl")?.getAttribute("data-keys")).toBe("off");
    });

    it("on again from the list, which the top bar's button still opens, and the next key works", async () => {
      await act(async () => menuSwitch()?.click());
      await act(async () => helpButton()?.click());
      expect(list()?.open).toBe(true);
      await act(async () => listSwitch()?.click());
      expect(menuSwitch()?.getAttribute("aria-checked")).toBe("true");
      await act(async () =>
        list()?.querySelector<HTMLButtonElement>('[aria-label="Close"]')?.click(),
      );

      await press("g");
      expect(chord()).toBe("on");
      await press("p");
      expect(router.push).toHaveBeenCalledExactlyOnceWith("/admin/pros");
    });

    it("keeps the choice in a cookie of the panel, for a year", async () => {
      const written: string[] = [];
      vi.spyOn(document, "cookie", "set").mockImplementation((value) => void written.push(value));
      await act(async () => menuSwitch()?.click());
      await act(async () => menuSwitch()?.click());
      expect(written).toEqual([
        `${KEYS_COOKIE}=0; Path=/admin; Max-Age=31536000; SameSite=Lax`,
        `${KEYS_COOKIE}=1; Path=/admin; Max-Age=31536000; SameSite=Lax`,
      ]);
    });

    // After a reload the layout reads the cookie and draws the frame with it (layout.test.ts).
    it("starts off when the server says the reader turned it off, and no key does anything", async () => {
      await act(async () => root.render(null));
      await act(async () => root.render(frame(ROUTES, true, false)));
      expect(menuSwitch()?.getAttribute("aria-checked")).toBe("false");
      await press("g");
      expect(chord()).toBe("off");
      await press("k");
      await press("?");
      expect(router.push).not.toHaveBeenCalled();
      expect(showModal).not.toHaveBeenCalled();
    });

    it.each(["textarea", "input", "select", "[contenteditable]"])(
      "on: still never fires while typing in a %s",
      async (field) => {
        const target = container.querySelector(field);
        expect(target).not.toBeNull();
        // jsdom does not compute isContentEditable from the attribute.
        if (field === "[contenteditable]") {
          Object.defineProperty(target, "isContentEditable", { value: true });
        }
        const first = await press("g", target ?? undefined);
        const second = await press("p", target ?? undefined);
        const help = await press("?", target ?? undefined);
        expect(router.push).not.toHaveBeenCalled();
        expect(showModal).not.toHaveBeenCalled();
        for (const event of [first, second, help]) expect(event.defaultPrevented).toBe(false);
      },
    );
  });
});
