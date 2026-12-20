"use client";

import { ChevronDown } from "lucide-react";
import {
  useActionState,
  useEffect,
  useRef,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

import { setLanguage, type LanguageState } from "../language/actions";

const FOCUS = "outline-none focus-visible:ring-2 focus-visible:ring-panel-brand-ink";

/** Up to two initials for the avatar: of the name, else of the email. */
export function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? [words[0], words[words.length - 1]] : words;
  return letters
    .map((word) => [...word][0] ?? "")
    .join("")
    .toUpperCase();
}

/**
 * The account menu of the top bar: a native disclosure (`<details>`), so it opens with a
 * click, Enter or Space before any script runs. The script only tidies up: Escape closes it
 * and gives the focus back to its button, and so does a click or a Tab that leaves it.
 */
export function UserMenu({
  label,
  name,
  children,
}: {
  /** The button's name: "Account". */
  label: string;
  name: string;
  children: ReactNode;
}) {
  const details = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    const close = (event: Event): void => {
      const menu = details.current;
      if (!menu?.open || !(event.target instanceof Element) || menu.contains(event.target)) return;
      // A dialog opened over the menu (the list of shortcuts, with `?`) takes the focus for
      // itself. The menu stays open under it, so the focus has somewhere to come back to.
      if (event.target.closest("dialog[open]")) return;
      menu.open = false;
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("focusin", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("focusin", close);
    };
  }, []);

  function onKeyDown(event: ReactKeyboardEvent<HTMLDetailsElement>): void {
    if (event.key !== "Escape" || !details.current?.open) return;
    details.current.open = false;
    details.current.querySelector("summary")?.focus();
  }

  return (
    <details ref={details} onKeyDown={onKeyDown} className="group/menu relative shrink-0">
      <summary
        aria-label={`${label}: ${name}`}
        className={`flex h-12 cursor-pointer list-none items-center gap-2 rounded-pill px-2 hover:bg-panel-sunken sm:pl-1 lg:h-10 [&::-webkit-details-marker]:hidden ${FOCUS}`}
      >
        <span
          aria-hidden
          className="grid size-8 shrink-0 place-items-center rounded-pill bg-panel-nav text-xs font-bold text-panel-nav-ink"
        >
          {initials(name)}
        </span>
        <span aria-hidden className="hidden max-w-40 truncate text-sm font-semibold sm:block">
          {name}
        </span>
        <ChevronDown
          aria-hidden
          className="hidden size-4 shrink-0 text-panel-muted transition-transform duration-200 ease-panel group-open/menu:rotate-180 sm:block"
        />
      </summary>
      <div className="absolute top-full right-0 z-30 mt-2 flex w-72 max-w-[calc(100vw-2rem)] animate-panel-enter flex-col rounded-md border border-panel-line bg-panel-raised shadow-panel-overlay">
        {children}
      </div>
    </details>
  );
}

const NOT_FAILED: LanguageState = { failed: false };

/**
 * The panel's language, kept on the staff member's account: one button per language, each
 * named in its own language, the current one pressed. The pressed one submits nothing.
 */
export function LanguageSwitch({
  locale,
  label,
  languages,
  error,
}: {
  locale: string;
  label: string;
  languages: { value: string; name: string }[];
  error: string;
}) {
  const [state, action, pending] = useActionState(setLanguage, NOT_FAILED);
  return (
    <form action={action} className="flex flex-col gap-2 px-4 py-3">
      <div className="flex items-center justify-between gap-3">
        <span id="panel-language" className="text-sm text-panel-muted">
          {label}
        </span>
        <div
          role="group"
          aria-labelledby="panel-language"
          className="inline-flex rounded-pill bg-panel-sunken p-1"
        >
          {languages.map(({ value, name }) => {
            const current = value === locale;
            return (
              <button
                key={value}
                type={current ? "button" : "submit"}
                name="locale"
                value={value}
                lang={value}
                aria-pressed={current}
                aria-disabled={pending && !current ? true : undefined}
                onClick={pending ? (event) => event.preventDefault() : undefined}
                className={`h-12 rounded-pill px-3 text-sm font-semibold lg:h-8 ${FOCUS} ${
                  current
                    ? "bg-panel-raised text-panel-ink ring-1 ring-panel-control ring-inset"
                    : "text-panel-muted hover:text-panel-ink"
                }`}
              >
                {name}
              </button>
            );
          })}
        </div>
      </div>
      {state.failed ? (
        <p role="alert" className="text-sm font-semibold text-panel-danger">
          {error}
        </p>
      ) : null}
    </form>
  );
}
