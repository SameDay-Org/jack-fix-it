"use client";

import { Keyboard, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useTransition } from "react";

import { Kbd } from "@/components/panel/kbd";
import { cn } from "@/lib/utils";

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

export type ShortcutSwitchText = {
  /** The switch's name: "Keyboard shortcuts". */
  label: string;
  on: string;
  off: string;
  /** What each state means, in a sentence: shown under the switch and said when it changes. */
  onHint: string;
  offHint: string;
};

export type ShortcutsText = {
  title: string;
  close: string;
  help: string;
  /** Between the two keys of a chord: "g then q". */
  then: string;
  toggle: ShortcutSwitchText;
};

const FOCUS = "outline-none focus-visible:ring-2 focus-visible:ring-panel-brand-ink";

/**
 * Turns the panel's character-key shortcuts on or off (WCAG 2.1.4). A switch with its name,
 * its state in words (never by color alone) and, under it, what that state means. The
 * sentence is a status, so a screen reader hears it when the state changes. The choice is
 * kept in a cookie (keys.ts) and counts from the next key pressed.
 */
export function ShortcutSwitch({
  text,
  className,
}: {
  text: ShortcutSwitchText;
  className?: string;
}) {
  const { keys, setKeys } = useShell();
  const hint = useId();
  return (
    <div className={cn("flex flex-col gap-1", className)}>
      <button
        type="button"
        role="switch"
        aria-checked={keys}
        aria-describedby={hint}
        onClick={() => setKeys(!keys)}
        className={`flex min-h-12 w-full items-center justify-between gap-3 rounded-sm text-left text-sm font-semibold text-panel-ink lg:min-h-10 ${FOCUS}`}
      >
        <span className="min-w-0 break-words">{text.label}</span>
        <span aria-hidden className="flex shrink-0 items-center gap-2">
          <span className="text-xs text-panel-muted">{keys ? text.on : text.off}</span>
          <span
            className={cn(
              "relative h-6 w-10 rounded-pill ring-1 transition-colors duration-150 ease-panel ring-inset",
              keys
                ? "bg-panel-brand-ink ring-panel-brand-ink"
                : "bg-panel-sunken ring-panel-control",
            )}
          >
            <span
              className={cn(
                "absolute top-1 left-1 size-4 rounded-pill bg-panel-raised ring-1 ring-panel-control transition-[translate] duration-150 ease-panel",
                keys && "translate-x-4",
              )}
            />
          </span>
        </span>
      </button>
      <p id={hint} role="status" className="text-xs text-panel-muted">
        {keys ? text.onHint : text.offHint}
      </p>
    </div>
  );
}

/**
 * The top bar's way to the list of shortcuts and to their switch, at every width: for whoever
 * has no `?` at hand, does not know the keys exist, or has turned them off.
 */
export function HelpButton({ label }: { label: string }) {
  const { openHelp } = useShell();
  return (
    <button
      type="button"
      data-help-open
      aria-haspopup="dialog"
      aria-label={label}
      title={label}
      onClick={openHelp}
      className={`grid size-12 shrink-0 place-items-center rounded-pill text-panel-muted hover:bg-panel-sunken hover:text-panel-ink lg:size-10 ${FOCUS}`}
    >
      <Keyboard aria-hidden className="size-5" />
    </button>
  );
}

/**
 * The panel's keyboard shortcuts, and the list of them with their switch. The list opens from
 * the top bar's button (`HelpButton`) and, while the shortcuts are on, with `?`. It is a native
 * modal dialog, so the browser keeps the focus in it, closes it on Escape and gives the focus
 * back to where it was. It sits beside the sidebar and the page, never inside one of them: it
 * opens over the drawer and over the account menu, which stay as they are under it.
 */
export function Shortcuts({ routes, text }: { routes: ShortcutRoute[]; text: ShortcutsText }) {
  const router = useRouter();
  const { setChord, keys, help, openHelp, closeHelp } = useShell();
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

  // The list follows the shell's state, which the top bar's button and `?` both set.
  useEffect(() => {
    const list = dialog.current;
    if (!list) return;
    if (help && !list.open) list.showModal();
    else if (!help && list.open) list.close();
  }, [help]);

  useEffect(() => {
    // Off: there is no listener at all. No key is read, none is kept from the page, and a `g`
    // already pressed is forgotten (the cleanup below runs when the switch goes off).
    if (!keys) return;
    let armed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const arm = (on: boolean): void => {
      clearTimeout(timer);
      armed = on;
      setChord(on);
      if (on) timer = setTimeout(() => arm(false), CHORD_MS);
    };
    const onKeyDown = (event: KeyboardEvent): void => {
      const open = dialog.current?.open ?? false;
      const shortcut = shortcutFor(event, armed, latest.current);
      arm(shortcut?.kind === "leader" && !open);
      if (!shortcut || shortcut.kind === "leader") return;
      event.preventDefault();
      if (shortcut.kind === "help") {
        if (open) closeHelp();
        else openHelp();
        return;
      }
      if (open) return; // the list is modal: nothing behind it moves
      const { href } = shortcut;
      beginNavigation();
      startGoing(() => router.push(href));
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      arm(false);
    };
  }, [router, setChord, keys, openHelp, closeHelp]);

  return (
    <dialog
      ref={dialog}
      aria-labelledby="panel-shortcuts-title"
      // Escape and the browser's own closing end here too: the shell's state follows.
      onClose={closeHelp}
      className="m-auto w-[calc(100%-2rem)] max-w-sm rounded-md border border-panel-line bg-panel-raised p-0 text-panel-ink shadow-panel-overlay backdrop:bg-panel-ink/50 open:animate-panel-enter"
    >
      <div className="flex items-center justify-between gap-3 border-b border-panel-line py-2 pr-2 pl-4">
        <h2 id="panel-shortcuts-title" className="text-sm font-bold">
          {text.title}
        </h2>
        <button
          type="button"
          aria-label={text.close}
          onClick={closeHelp}
          className={`relative grid size-10 place-items-center rounded-pill text-panel-muted after:absolute after:-inset-1 hover:bg-panel-sunken hover:text-panel-ink lg:after:hidden ${FOCUS}`}
        >
          <X aria-hidden className="size-4" />
        </button>
      </div>
      <ShortcutSwitch text={text.toggle} className="border-b border-panel-line px-4 py-2" />
      {/* Off: the list stays, to say what the switch would bring back, in the muted ink. */}
      <dl
        data-keys={keys ? "on" : "off"}
        className={cn("flex flex-col px-4 py-2 text-sm", !keys && "text-panel-muted")}
      >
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
  );
}
