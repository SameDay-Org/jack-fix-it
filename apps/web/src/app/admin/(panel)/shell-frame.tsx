"use client";

import { usePathname } from "next/navigation";
import {
  createContext,
  use,
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { RAIL_COOKIE, RAIL_ON } from "./rail";

const RAIL_MAX_AGE = 60 * 60 * 24 * 365;
/** From this width the sidebar is part of the page; under it, a drawer over the page. */
export const SIDEBAR_QUERY = "(min-width: 64rem)";

type Shell = {
  rail: boolean;
  drawer: boolean;
  toggleRail: () => void;
  openDrawer: () => void;
  closeDrawer: () => void;
  /** `g` was pressed: the sidebar shows each section's key. */
  setChord: (on: boolean) => void;
};

const ShellContext = createContext<Shell | null>(null);

export function useShell(): Shell {
  const shell = use(ShellContext);
  if (!shell) throw new Error("useShell needs the panel's ShellFrame above it");
  return shell;
}

function rememberRail(on: boolean): void {
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${RAIL_COOKIE}=${on ? RAIL_ON : "0"}; Path=/admin; Max-Age=${RAIL_MAX_AGE}; SameSite=Lax${secure}`;
}

/**
 * The panel's frame and its three states, as attributes the styles read (theme/panel.css):
 * the rail, the drawer and a pending shortcut. The drawer belongs to the page it was opened
 * on, so going anywhere closes it.
 */
export function ShellFrame({
  initialRail,
  lang,
  className,
  children,
}: {
  initialRail: boolean;
  lang: string;
  className: string;
  children: ReactNode;
}) {
  const pathname = usePathname();
  const [rail, setRail] = useState(initialRail);
  const [drawerOn, setDrawerOn] = useState<string | null>(null);
  const [chord, setChord] = useState(false);
  const drawer = drawerOn === pathname;
  // The reader left the page the drawer was opened on: it is closed for good, not until they
  // come back to that page.
  if (drawerOn !== null && !drawer) setDrawerOn(null);
  const closeDrawer = useCallback(() => setDrawerOn(null), []);

  // A window that grows into the sidebar's width has no drawer to keep open.
  useEffect(() => {
    const wide = window.matchMedia(SIDEBAR_QUERY);
    const onChange = (): void => {
      if (wide.matches) setDrawerOn(null);
    };
    wide.addEventListener("change", onChange);
    return () => wide.removeEventListener("change", onChange);
  }, []);

  const shell = useMemo<Shell>(
    () => ({
      rail,
      drawer,
      toggleRail: () => {
        rememberRail(!rail);
        setRail(!rail);
      },
      openDrawer: () => setDrawerOn(pathname),
      closeDrawer,
      setChord,
    }),
    [rail, drawer, pathname, closeDrawer],
  );

  return (
    <ShellContext value={shell}>
      <div
        data-panel
        data-rail={rail ? "on" : "off"}
        data-drawer={drawer ? "open" : "closed"}
        data-chord={chord ? "on" : "off"}
        lang={lang}
        className={className}
      >
        {children}
      </div>
    </ShellContext>
  );
}

/** Everything beside the sidebar: out of reach (inert) while the drawer covers it. */
export function ShellBody({ className, children }: { className: string; children: ReactNode }) {
  const { drawer } = useShell();
  return (
    <div inert={drawer} className={className}>
      {children}
    </div>
  );
}
