"use client";

import { Menu, PanelLeftClose, PanelLeftOpen, X } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";

import { useShell } from "./shell-frame";

const ON_NAVY =
  "outline-none focus-visible:ring-2 focus-visible:ring-panel-brand hover:bg-panel-nav-raised hover:text-panel-nav-ink";
const ICON_BUTTON = `size-12 shrink-0 place-items-center rounded-sm text-panel-nav-muted lg:size-10 ${ON_NAVY}`;

/** What Tab can reach inside the drawer, in order. */
function reachable(container: HTMLElement): HTMLElement[] {
  return [...container.querySelectorAll<HTMLElement>("a[href], button:not([disabled])")].filter(
    (element) => element.getClientRects().length > 0 || element === document.activeElement,
  );
}

/**
 * Keeps Tab inside the open drawer: from its last control to its first, and back with
 * Shift+Tab. Returns the control it moved the focus to, if it had to.
 */
export function trapTab(
  container: HTMLElement,
  event: Pick<KeyboardEvent, "key" | "shiftKey" | "preventDefault">,
  controls: HTMLElement[] = reachable(container),
): HTMLElement | null {
  if (event.key !== "Tab" || controls.length === 0) return null;
  const first = controls[0];
  const last = controls[controls.length - 1];
  const active = document.activeElement;
  const next =
    event.shiftKey && (active === first || !container.contains(active))
      ? last
      : !event.shiftKey && (active === last || !container.contains(active))
        ? first
        : null;
  if (!next) return null;
  event.preventDefault();
  next.focus();
  return next;
}

/**
 * The navy sidebar. From 64rem it is a column of the page, full or collapsed to an icon rail.
 * Under that it is a drawer over the page: a dialog while open (the focus goes in and stays
 * in, Escape or the dimmed page closes it, and the focus returns to the button that opened it).
 */
export function Sidebar({ label, children }: { label: string; children: ReactNode }) {
  const { drawer, closeDrawer } = useShell();
  const aside = useRef<HTMLElement>(null);
  const opener = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const panel = aside.current;
    if (!drawer || !panel) return;
    // A browser that does not focus a button on a click leaves the focus on the body: the
    // button that opens the drawer is then the one to go back to.
    const active = document.activeElement;
    opener.current =
      active instanceof HTMLElement && active !== document.body
        ? active
        : document.querySelector<HTMLElement>("[data-drawer-open]");
    panel.querySelector<HTMLElement>("[data-drawer-close]")?.focus();
    // On the document, not on the drawer: a click on an empty part of the drawer leaves the
    // focus on the body, and Escape and Tab are still the drawer's.
    const onKeyDown = (event: KeyboardEvent): void => {
      // A dialog opened over the drawer (the list of shortcuts) is the topmost: Escape and Tab
      // are its own, and the drawer stays as it is under it.
      if (document.querySelector("dialog[open]")) return;
      if (event.key === "Escape") closeDrawer();
      else trapTab(panel, event);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      opener.current?.focus();
    };
  }, [drawer, closeDrawer]);

  return (
    <>
      <div
        aria-hidden
        onClick={closeDrawer}
        className="pointer-events-none fixed inset-0 z-30 bg-panel-ink/50 opacity-0 transition-opacity duration-200 ease-panel lg:hidden drawer:pointer-events-auto drawer:opacity-100"
      />
      {/* Hidden while closed, so Tab skips it. It becomes visible at once on opening (the focus
          moves into it in the same frame) and hidden only after it has slid away on closing:
          visibility has no duration, and a delay of the slide's length in the closed state. */}
      <aside
        ref={aside}
        role={drawer ? "dialog" : undefined}
        aria-modal={drawer ? true : undefined}
        aria-label={drawer ? label : undefined}
        className="invisible fixed inset-y-0 left-0 z-40 flex w-72 max-w-[85vw] -translate-x-full flex-col overflow-y-auto bg-panel-nav text-panel-nav-ink transition-[translate,visibility,width] delay-[0s,200ms,0s] duration-[200ms,0s,200ms] ease-panel lg:visible lg:sticky lg:top-0 lg:z-30 lg:h-dvh lg:w-60 lg:max-w-none lg:shrink-0 lg:translate-x-0 rail:w-16 rail:overflow-visible drawer:visible drawer:translate-x-0 drawer:shadow-panel-overlay drawer:delay-0"
      >
        {children}
      </aside>
    </>
  );
}

/** The top bar's menu button, where the sidebar is a drawer. */
export function DrawerButton({ label }: { label: string }) {
  const { drawer, openDrawer } = useShell();
  return (
    <button
      type="button"
      data-drawer-open
      aria-label={label}
      aria-expanded={drawer}
      onClick={openDrawer}
      className="-ml-2 grid size-12 shrink-0 place-items-center rounded-sm text-panel-ink outline-none hover:bg-panel-sunken focus-visible:ring-2 focus-visible:ring-panel-brand-ink lg:hidden"
    >
      <Menu aria-hidden className="size-5" />
    </button>
  );
}

/** Closes the drawer, from inside it. */
export function DrawerClose({ label }: { label: string }) {
  const { closeDrawer } = useShell();
  return (
    <button
      type="button"
      data-drawer-close
      aria-label={label}
      onClick={closeDrawer}
      className={`${ICON_BUTTON} grid lg:hidden`}
    >
      <X aria-hidden className="size-5" />
    </button>
  );
}

/** Collapses the sidebar to its icons, and back (where the sidebar is a column). */
export function RailToggle({ collapse, expand }: { collapse: string; expand: string }) {
  const { rail, toggleRail } = useShell();
  const Icon = rail ? PanelLeftOpen : PanelLeftClose;
  return (
    <button
      type="button"
      data-rail-toggle
      aria-label={rail ? expand : collapse}
      onClick={toggleRail}
      className={`${ICON_BUTTON} hidden lg:grid`}
    >
      <Icon aria-hidden className="size-5" />
    </button>
  );
}
