"use client";

import { Keyboard, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useTransition } from "react";

import { Kbd } from "@/components/panel/kbd";

import { beginNavigation, endNavigation } from "./nav-progress";
import { useShell } from "./shell-frame";

/** After `g`, how long the section's key may take. */
export const CHORD_MS = 1500;
const LEADER = "g";
const HELP = "?";

export type ShortcutRoute = { key: string; href: string; label: string };
export type Shortcut = { kind: "leader" } | { kind: "help" } | { kind: "go"; href: string } | null;

/** Typing into a field is typing, never a shortcut. */
export function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

/**
 * What a key press means: `g` arms the chord, the next key within CHORD_MS opens its section,
 * `?` shows the list. Nothing while typing in a field, with Ctrl, Alt or Cmd held (the
 * browser's own shortcuts), or for a key held down.
 */
export function shortcutFor(
  event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "repeat" | "target">,
  armed: boolean,
  routes: ShortcutRoute[],
): Shortcut {
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat || isTyping(event.target)) {
    return null;
  }
  const key = event.key.toLowerCase();
  if (armed) {
    const route = routes.find((candidate) => candidate.key === key);
    return route ? { kind: "go", href: route.href } : null;
  }
  if (key === LEADER) return { kind: "leader" };
  if (key === HELP) return { kind: "help" };
  return null;
}

export type ShortcutsText = {
  title: string;
  open: string;
  close: string;
  help: string;
  /** Between the two keys of a chord: "g then q". */
  then: string;
};

/**
 * The panel's keyboard shortcuts, and the list of them: a button at the foot of the sidebar,
 * and `?`. The list is a native modal dialog, so the browser keeps the focus in it, closes it
 * on Escape and gives the focus back.
 */
export function Shortcuts({ routes, text }: { routes: ShortcutRoute[]; text: ShortcutsText }) {
  const router = useRouter();
  const { setChord } = useShell();
  const dialog = useRef<HTMLDialogElement>(null);
  const [going, startGoing] = useTransition();
  // The routes arrive as a new list each time the layout is rendered again (the queue reads
  // itself every 30 s): the listener reads the latest and is not set again for it.
  const latest = useRef(routes);
  useEffect(() => {
    latest.current = routes;
  }, [routes]);

  // A chord's navigation has settled, wherever it ended, and the route bar ends with it: the
  // bar otherwise waits for the address to change, and `g q` on the queue changes nothing.
  useEffect(() => {
    if (!going) return;
    return () => endNavigation();
  }, [going]);

  useEffect(() => {
    let armed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const arm = (on: boolean): void => {
      clearTimeout(timer);
      armed = on;
      setChord(on);
      if (on) timer = setTimeout(() => arm(false), CHORD_MS);
    };
    const onKeyDown = (event: KeyboardEvent): void => {
      const list = dialog.current;
      const shortcut = shortcutFor(event, armed, latest.current);
      arm(shortcut?.kind === "leader" && !list?.open);
      if (!shortcut || shortcut.kind === "leader") return;
      event.preventDefault();
      if (shortcut.kind === "help") {
        if (list?.open) list.close();
        else list?.showModal();
        return;
      }
      if (list?.open) return; // the list is modal: nothing behind it moves
      const { href } = shortcut;
      beginNavigation();
      startGoing(() => router.push(href));
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      arm(false);
    };
  }, [router, setChord]);

  return (
    <>
      <button
        type="button"
        onClick={() => dialog.current?.showModal()}
        className="hidden h-10 w-full items-center gap-3 rounded-sm px-3 text-sm text-panel-nav-muted outline-none hover:bg-panel-nav-raised/60 hover:text-panel-nav-ink focus-visible:ring-2 focus-visible:ring-panel-brand lg:flex rail:justify-center rail:px-0"
      >
        <Keyboard aria-hidden className="size-5 shrink-0" />
        <span className="min-w-0 flex-1 truncate text-left rail:sr-only">{text.open}</span>
        <Kbd aria-hidden tone="nav" className="rail:hidden">
          {HELP}
        </Kbd>
      </button>
      <dialog
        ref={dialog}
        aria-labelledby="panel-shortcuts-title"
        className="m-auto w-full max-w-sm rounded-md border border-panel-line bg-panel-raised p-0 text-panel-ink shadow-panel-overlay backdrop:bg-panel-ink/50 open:animate-panel-enter"
      >
        <div className="flex items-center justify-between gap-3 border-b border-panel-line py-2 pr-2 pl-4">
          <h2 id="panel-shortcuts-title" className="text-sm font-bold">
            {text.title}
          </h2>
          <button
            type="button"
            aria-label={text.close}
            onClick={() => dialog.current?.close()}
            className="relative grid size-10 place-items-center rounded-pill text-panel-muted after:absolute after:-inset-1 lg:after:hidden outline-none hover:bg-panel-sunken hover:text-panel-ink focus-visible:ring-2 focus-visible:ring-panel-brand-ink"
          >
            <X aria-hidden className="size-4" />
          </button>
        </div>
        <dl className="flex flex-col px-4 py-2 text-sm">
          {routes.map((route) => (
            <div key={route.key} className="flex min-h-9 items-center justify-between gap-4">
              <dt className="min-w-0 break-words">{route.label}</dt>
              <dd className="flex shrink-0 items-center gap-1 text-xs text-panel-muted">
                <Kbd>{LEADER}</Kbd>
                {text.then}
                <Kbd>{route.key}</Kbd>
              </dd>
            </div>
          ))}
          <div className="flex min-h-9 items-center justify-between gap-4">
            <dt className="min-w-0 break-words">{text.help}</dt>
            <dd className="shrink-0">
              <Kbd>{HELP}</Kbd>
            </dd>
          </div>
        </dl>
      </dialog>
    </>
  );
}
