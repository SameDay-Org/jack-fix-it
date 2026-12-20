// @vitest-environment jsdom
import { act, createElement, type AnchorHTMLAttributes, type MouseEvent } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { path, status } = vi.hoisted(() => ({
  path: { current: "/admin/queue" },
  /** What Next says of a link's own navigation: on its way, or settled. */
  status: { pending: false },
}));

vi.mock("next/navigation", () => ({ usePathname: () => path.current }));
// As Next's link does, the click does not load the address (jsdom cannot).
vi.mock("next/link", () => ({
  useLinkStatus: () => ({ pending: status.pending }),
  default: ({ onClick, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) =>
    createElement("a", {
      ...props,
      onClick: (event: MouseEvent<HTMLAnchorElement>) => {
        event.preventDefault();
        onClick?.(event);
      },
    }),
}));

import { element } from "@/lib/test-helpers";

import { NavLink } from "./nav-link";
import { beginNavigation, progressPhase, PROGRESS_DELAY_MS } from "./nav-progress";
import { RAIL_COOKIE } from "./rail";
import { ShellBody, ShellFrame, SIDEBAR_QUERY } from "./shell-frame";
import { DrawerButton, DrawerClose, RailToggle, Sidebar, trapTab } from "./sidebar";

let root: Root;
let container: HTMLDivElement;
/** The width query of the test's window: what it answers, and who listens to it. */
let wide: { matches: boolean; listeners: Set<() => void> };

function shell(initialRail = false) {
  return element(
    ShellFrame,
    { initialRail, initialKeys: true, lang: "en", className: "frame" },
    element(
      Sidebar,
      { label: "Panel" },
      createElement(RailToggle, { collapse: "Collapse the sidebar", expand: "Expand the sidebar" }),
      createElement(DrawerClose, { label: "Close the menu" }),
      createElement(NavLink, {
        place: { href: "/admin/queue", also: ["/admin/requests"] },
        icon: null,
        label: "Queue",
        shortcut: "q",
      }),
      createElement(NavLink, {
        place: { href: "/admin/pros" },
        icon: null,
        label: "Pros",
        shortcut: "p",
      }),
    ),
    element(
      ShellBody,
      { className: "body" },
      createElement(DrawerButton, { label: "Open the menu" }),
      createElement("a", { href: "/admin/kpis" }, "A link on the page"),
    ),
  );
}

const frame = () => container.querySelector<HTMLElement>("[data-panel]");
const aside = () => container.querySelector<HTMLElement>("aside");
const named = (label: string) =>
  container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
const link = (href: string) => container.querySelector<HTMLAnchorElement>(`a[href="${href}"]`);

async function press(key: string, shiftKey = false): Promise<KeyboardEvent> {
  const event = new KeyboardEvent("keydown", { key, shiftKey, bubbles: true, cancelable: true });
  await act(async () => {
    (document.activeElement ?? document.body).dispatchEvent(event);
  });
  return event;
}

beforeEach(async () => {
  path.current = "/admin/queue";
  status.pending = false;
  wide = { matches: false, listeners: new Set() };
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return query === SIDEBAR_QUERY && wide.matches;
    },
    addEventListener: (_type: string, listener: () => void) => wide.listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => wide.listeners.delete(listener),
  }));
  // jsdom lays nothing out: every control counts as on screen.
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  document.cookie = `${RAIL_COOKIE}=; Path=/; Max-Age=0`;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root.render(shell()));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("the icon rail", () => {
  it("starts as the server drew it", async () => {
    expect(frame()?.dataset.rail).toBe("off");
    await act(async () => root.render(null));
    await act(async () => root.render(shell(true)));
    expect(frame()?.dataset.rail).toBe("on");
    expect(named("Expand the sidebar")).not.toBeNull();
  });

  it("collapses and expands, and says which the button does next", async () => {
    await act(async () => named("Collapse the sidebar")?.click());
    expect(frame()?.dataset.rail).toBe("on");
    expect(named("Collapse the sidebar")).toBeNull();
    await act(async () => named("Expand the sidebar")?.click());
    expect(frame()?.dataset.rail).toBe("off");
    // Its name says what it does next, and that is all it says: not also "pressed".
    expect(named("Collapse the sidebar")?.hasAttribute("aria-pressed")).toBe(false);
    expect(named("Expand the sidebar")).toBeNull();
  });

  it("remembers the choice in a cookie of the panel, for a year", async () => {
    const written: string[] = [];
    vi.spyOn(document, "cookie", "set").mockImplementation((value) => void written.push(value));
    await act(async () => named("Collapse the sidebar")?.click());
    await act(async () => named("Expand the sidebar")?.click());
    expect(written).toEqual([
      `${RAIL_COOKIE}=1; Path=/admin; Max-Age=31536000; SameSite=Lax`,
      `${RAIL_COOKIE}=0; Path=/admin; Max-Age=31536000; SameSite=Lax`,
    ]);
  });
});

describe("the drawer", () => {
  async function open(): Promise<void> {
    named("Open the menu")?.focus();
    await act(async () => named("Open the menu")?.click());
  }

  it("is closed at first: the sidebar is no dialog and the page is in reach", () => {
    expect(frame()?.dataset.drawer).toBe("closed");
    expect(aside()?.hasAttribute("role")).toBe(false);
    expect(container.querySelector(".body")?.hasAttribute("inert")).toBe(false);
    expect(named("Open the menu")?.getAttribute("aria-expanded")).toBe("false");
  });

  it("opens as a named modal dialog, takes the focus and puts the page out of reach", async () => {
    await open();
    expect(frame()?.dataset.drawer).toBe("open");
    expect(aside()?.getAttribute("role")).toBe("dialog");
    expect(aside()?.getAttribute("aria-modal")).toBe("true");
    expect(aside()?.getAttribute("aria-label")).toBe("Panel");
    expect(document.activeElement).toBe(named("Close the menu"));
    expect(container.querySelector(".body")?.hasAttribute("inert")).toBe(true);
  });

  // A browser cannot focus what is hidden, and jsdom does not know: with a transition on
  // visibility the drawer was still hidden when the focus was sent in, and the focus stayed
  // behind on the page. So visibility has no duration, and waits only on the way out.
  it("is visible in the frame it opens, and hidden only once it has slid away", () => {
    const classes = aside()?.className.split(" ") ?? [];
    expect(classes).toEqual(
      expect.arrayContaining([
        "invisible",
        "drawer:visible",
        "transition-[translate,visibility,width]",
        "duration-[200ms,0s,200ms]",
        "delay-[0s,200ms,0s]",
        "drawer:delay-0",
      ]),
    );
  });

  it("keeps Tab inside: after the last control comes the first, and back", async () => {
    await open();
    const first = named("Collapse the sidebar");
    const last = link("/admin/pros");

    last?.focus();
    const forward = await press("Tab");
    expect(document.activeElement).toBe(first);
    expect(forward.defaultPrevented).toBe(true);

    const back = await press("Tab", true);
    expect(document.activeElement).toBe(last);
    expect(back.defaultPrevented).toBe(true);

    // In the middle the browser moves the focus by itself.
    named("Close the menu")?.focus();
    expect((await press("Tab")).defaultPrevented).toBe(false);
  });

  it("closes on Escape and gives the focus back to the button that opened it", async () => {
    await open();
    await press("Escape");
    expect(frame()?.dataset.drawer).toBe("closed");
    expect(document.activeElement).toBe(named("Open the menu"));
    expect(container.querySelector(".body")?.hasAttribute("inert")).toBe(false);
  });

  it("answers Escape and Tab when the focus fell out of it, onto the body", async () => {
    await open();
    // A click on an empty part of the drawer.
    (document.activeElement as HTMLElement).blur();
    expect(document.activeElement).toBe(document.body);
    const tab = await press("Tab");
    expect(tab.defaultPrevented).toBe(true);
    expect(aside()?.contains(document.activeElement)).toBe(true);

    (document.activeElement as HTMLElement).blur();
    await press("Escape");
    expect(frame()?.dataset.drawer).toBe("closed");
  });

  it("gives the focus back to the menu button where a click did not focus it", async () => {
    // Safari: the button is clicked and the focus stays on the body.
    (document.activeElement as HTMLElement | null)?.blur();
    await act(async () => named("Open the menu")?.click());
    expect(document.activeElement).toBe(named("Close the menu"));
    await press("Escape");
    expect(document.activeElement).toBe(named("Open the menu"));
  });

  it("closes from its own button and from the dimmed page", async () => {
    await open();
    await act(async () => named("Close the menu")?.click());
    expect(frame()?.dataset.drawer).toBe("closed");

    await open();
    await act(async () => container.querySelector<HTMLElement>("[aria-hidden]")?.click());
    expect(frame()?.dataset.drawer).toBe("closed");
  });

  it("closes when a section is chosen, the open one included", async () => {
    await open();
    await act(async () => link("/admin/queue")?.click());
    expect(frame()?.dataset.drawer).toBe("closed");
  });

  it("does not follow the reader to another page, and is not waiting when they come back", async () => {
    await open();
    path.current = "/admin/pros";
    await act(async () => root.render(shell()));
    expect(frame()?.dataset.drawer).toBe("closed");
    expect(container.querySelector(".body")?.hasAttribute("inert")).toBe(false);

    // Back on the page it was opened on (the browser's Back): still closed.
    path.current = "/admin/queue";
    await act(async () => root.render(shell()));
    expect(frame()?.dataset.drawer).toBe("closed");
    expect(aside()?.hasAttribute("role")).toBe(false);
    expect(container.querySelector(".body")?.hasAttribute("inert")).toBe(false);
  });

  it("closes when the window grows into the sidebar's width", async () => {
    await open();
    wide.matches = true;
    await act(async () => wide.listeners.forEach((listener) => listener()));
    expect(frame()?.dataset.drawer).toBe("closed");
  });

  it("leaves Tab and Escape alone while it is closed", async () => {
    link("/admin/pros")?.focus();
    expect((await press("Tab")).defaultPrevented).toBe(false);
    await press("Escape");
    expect(document.activeElement).toBe(link("/admin/pros"));
  });
});

describe("trapTab", () => {
  it("only answers Tab, and only with something to move to", () => {
    const box = document.createElement("div");
    const event = { key: "Enter", shiftKey: false, preventDefault: vi.fn() };
    expect(trapTab(box, event, [document.createElement("a")])).toBeNull();
    expect(trapTab(box, { ...event, key: "Tab" }, [])).toBeNull();
    expect(event.preventDefault).not.toHaveBeenCalled();
  });

  it("brings a focus that is outside back in", () => {
    const box = document.createElement("div");
    const [first, last] = [document.createElement("button"), document.createElement("button")];
    box.append(first, last);
    document.body.append(box);
    const event = { key: "Tab", shiftKey: false, preventDefault: vi.fn() };
    expect(trapTab(box, event, [first, last])).toBe(first);
    expect(trapTab(box, { ...event, shiftKey: true }, [first, last])).toBe(last);
    box.remove();
  });
});

describe("a section's link", () => {
  it("marks the open section, a record under it included", async () => {
    expect(link("/admin/queue")?.getAttribute("aria-current")).toBe("page");
    expect(link("/admin/pros")?.hasAttribute("aria-current")).toBe(false);
    path.current = "/admin/requests/2a7d0c4e-1111-4222-8333-944455556666";
    await act(async () => root.render(shell()));
    expect(link("/admin/queue")?.getAttribute("aria-current")).toBe("page");
  });

  it("keeps its name for a screen reader, and its key out of it", () => {
    const queue = link("/admin/queue");
    expect(queue?.querySelector("kbd")?.getAttribute("aria-hidden")).toBe("true");
    expect(queue?.querySelector("kbd")?.textContent).toBe("q");
    expect(queue?.textContent).toBe("Queueq");
  });
});

describe("a section's link and the route bar", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.advanceTimersByTime(60_000); // the bar back to rest
    vi.useRealTimers();
  });

  // Home sends an agent back to the queue: the address never changes, so nothing else would
  // tell the bar that the navigation is over.
  it("ends the bar when its navigation settles, even on the address it began from", async () => {
    beginNavigation();
    status.pending = true;
    await act(async () => root.render(shell()));
    await act(async () => vi.advanceTimersByTime(PROGRESS_DELAY_MS));
    expect(progressPhase()).toBe("loading");

    status.pending = false;
    await act(async () => root.render(shell()));
    expect(progressPhase()).toBe("done");
  });

  it("leaves the bar alone while nothing of its own is on the way", async () => {
    beginNavigation();
    await act(async () => vi.advanceTimersByTime(PROGRESS_DELAY_MS));
    await act(async () => root.render(shell()));
    expect(progressPhase()).toBe("loading");
  });
});
