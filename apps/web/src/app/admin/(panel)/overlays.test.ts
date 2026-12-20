// @vitest-environment jsdom
import {
  act,
  createElement,
  type AnchorHTMLAttributes,
  type MouseEvent as ReactMouseEvent,
} from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("next/navigation", () => ({
  usePathname: () => "/admin/queue",
  useRouter: () => ({ push: vi.fn() }),
}));
// As Next's link does, the click does not load the address (jsdom cannot).
vi.mock("next/link", () => ({
  useLinkStatus: () => ({ pending: false }),
  default: ({ onClick, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) =>
    createElement("a", {
      ...props,
      onClick: (event: ReactMouseEvent<HTMLAnchorElement>) => {
        event.preventDefault();
        onClick?.(event);
      },
    }),
}));
vi.mock("../language/actions", () => ({ setLanguage: vi.fn() }));

import { element } from "@/lib/test-helpers";

import { NavLink } from "./nav-link";
import { ShellBody, ShellFrame } from "./shell-frame";
import { HelpButton, Shortcuts, ShortcutSwitch, type ShortcutsText } from "./shortcuts";
import { DrawerButton, DrawerClose, Sidebar } from "./sidebar";
import { UserMenu } from "./user-menu";

const TEXT: ShortcutsText = {
  title: "Keyboard shortcuts",
  close: "Close",
  help: "Show this list",
  then: "then",
  toggle: { label: "Keyboard shortcuts", on: "On", off: "Off", onHint: "On.", offHint: "Off." },
};

/**
 * The shell's three overlays together, as the layout builds them: the drawer, the account menu
 * and the list of shortcuts, which opens over either. One at a time each is covered by its own
 * tests; these are about two at once (#792, B2: Escape closed the list and the drawer under it,
 * and the focus fell to the body).
 */
describe("the list of shortcuts over another overlay", () => {
  let root: Root;
  let container: HTMLDivElement;
  /** What had the focus when the dialog opened: a browser gives it back on closing. */
  let before: Element | null = null;

  const frame = () => container.querySelector<HTMLElement>("[data-panel]");
  const aside = () => container.querySelector<HTMLElement>("aside");
  const list = () => container.querySelector<HTMLDialogElement>("dialog");
  const body = () => container.querySelector<HTMLElement>(".body");
  const named = (label: string) =>
    container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
  const pros = () => container.querySelector<HTMLAnchorElement>('a[href="/admin/pros"]');
  const menu = () => container.querySelector<HTMLDetailsElement>("details");
  const logOut = () => container.querySelector<HTMLButtonElement>("details button.log-out");

  async function press(key: string): Promise<KeyboardEvent> {
    const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
    await act(async () => {
      (document.activeElement ?? document.body).dispatchEvent(event);
    });
    return event;
  }

  /** Escape as a browser handles it: the key, then the topmost modal dialog closes itself. */
  async function escape(): Promise<void> {
    const event = await press("Escape");
    const open = list();
    if (open?.open && !event.defaultPrevented) await act(async () => open.close());
  }

  beforeEach(async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }));
    // jsdom lays nothing out: every control counts as on screen.
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
      {},
    ] as unknown as DOMRectList);
    // jsdom's dialog has no modal methods. These do what a browser does around the focus: it
    // goes into the dialog on opening and back to where it was on closing.
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      before = document.activeElement;
      this.setAttribute("open", "");
      this.querySelector<HTMLElement>("button")?.focus();
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open");
      this.dispatchEvent(new Event("close"));
      if (before instanceof HTMLElement && before.isConnected) before.focus();
    };
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    await act(async () =>
      root.render(
        element(
          ShellFrame,
          { initialRail: false, initialKeys: true, lang: "en", className: "frame" },
          element(
            Sidebar,
            { key: "s", label: "Panel" },
            createElement(DrawerClose, { key: "c", label: "Close the menu" }),
            createElement(NavLink, {
              key: "p",
              place: { href: "/admin/pros" },
              icon: null,
              label: "Pros",
              shortcut: "p",
            }),
          ),
          element(
            ShellBody,
            { key: "b", className: "body" },
            createElement(DrawerButton, { key: "d", label: "Open the menu" }),
            createElement(HelpButton, { key: "h", label: "Keyboard shortcuts" }),
            element(
              UserMenu,
              { key: "m", label: "Account", name: "Avery Stone" },
              createElement(ShortcutSwitch, { key: "k", text: TEXT.toggle }),
              createElement(
                "button",
                { key: "o", type: "button", className: "log-out" },
                "Log out",
              ),
            ),
          ),
          createElement(Shortcuts, {
            key: "l",
            routes: [{ key: "p", href: "/admin/pros", label: "Go to Pros" }],
            text: TEXT,
          }),
        ),
      ),
    );
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function openDrawer(): Promise<void> {
    named("Open the menu")?.focus();
    await act(async () => named("Open the menu")?.click());
    expect(frame()?.dataset.drawer).toBe("open");
  }

  it("is not inside the sidebar or the page, so neither can hide it or put it out of reach", () => {
    expect(list()?.closest("aside")).toBeNull();
    expect(list()?.closest(".body")).toBeNull();
  });

  it("Escape closes the list alone: the drawer under it stays open and gets the focus back", async () => {
    await openDrawer();
    pros()?.focus();
    await press("?");
    expect(list()?.open).toBe(true);
    expect(list()?.contains(document.activeElement)).toBe(true);
    expect(frame()?.dataset.drawer).toBe("open");

    await escape();
    expect(list()?.open).toBe(false);
    // The drawer is as it was: open, a dialog, the page out of reach, the focus on its link.
    expect(frame()?.dataset.drawer).toBe("open");
    expect(aside()?.getAttribute("role")).toBe("dialog");
    expect(body()?.hasAttribute("inert")).toBe(true);
    expect(document.activeElement).toBe(pros());

    // The next Escape is the drawer's, and the focus goes back to the button that opened it.
    await escape();
    expect(frame()?.dataset.drawer).toBe("closed");
    expect(document.activeElement).toBe(named("Open the menu"));
    expect(body()?.hasAttribute("inert")).toBe(false);
  });

  it("the list's own Close button leaves the drawer open too", async () => {
    await openDrawer();
    await press("?");
    await act(async () =>
      list()?.querySelector<HTMLButtonElement>('[aria-label="Close"]')?.click(),
    );
    expect(list()?.open).toBe(false);
    expect(frame()?.dataset.drawer).toBe("open");
    expect(document.activeElement).toBe(named("Close the menu"));
  });

  it("Tab in the list is the list's: the drawer under it does not take the key or the focus", async () => {
    await openDrawer();
    await press("?");
    const inList = document.activeElement;
    const tab = await press("Tab");
    expect(tab.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(inList);
    expect(aside()?.contains(document.activeElement)).toBe(false);

    // With the list gone, Tab is the drawer's again and stays in it.
    await escape();
    (document.activeElement as HTMLElement).blur();
    expect((await press("Tab")).defaultPrevented).toBe(true);
    expect(aside()?.contains(document.activeElement)).toBe(true);
  });

  it("the account menu stays open under the list, so the focus has somewhere to come back to", async () => {
    const details = menu();
    if (!details) throw new Error("no menu");
    details.open = true;
    logOut()?.focus();
    await press("?");
    expect(list()?.open).toBe(true);
    // The focus moved into the list: that alone must not close the menu behind it.
    await act(async () => {
      list()?.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    });
    expect(details.open).toBe(true);

    await escape();
    expect(list()?.open).toBe(false);
    expect(details.open).toBe(true);
    expect(document.activeElement).toBe(logOut());

    // And the next Escape is the menu's.
    await press("Escape");
    expect(details.open).toBe(false);
    expect(document.activeElement).toBe(details.querySelector("summary"));
  });

  it("opened from the top bar, the list gives the focus back to its button", async () => {
    named("Keyboard shortcuts")?.focus();
    await act(async () => named("Keyboard shortcuts")?.click());
    expect(list()?.open).toBe(true);
    await escape();
    expect(document.activeElement).toBe(named("Keyboard shortcuts"));
  });
});
