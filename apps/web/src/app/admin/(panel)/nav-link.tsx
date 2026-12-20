"use client";

import Link, { useLinkStatus } from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { Kbd } from "@/components/panel/kbd";

import { endNavigation } from "./nav-progress";
import { inSection, type SectionPlace } from "./section";
import { useShell } from "./shell-frame";

/**
 * Tells the route bar that this link's navigation has settled. The bar otherwise ends when
 * the address changes, and a section may answer with a redirect to the page already open
 * (Home sends an agent to the queue), which changes nothing.
 */
function Settled() {
  const { pending } = useLinkStatus();
  useEffect(() => {
    if (!pending) return;
    return () => endNavigation();
  }, [pending]);
  return null;
}

/**
 * A section's link in the sidebar. The open section is marked three ways (a lime tab on the
 * sidebar's edge, a raised row, bold text) and named `aria-current`. On the icon rail the name
 * becomes a tooltip, still the link's name for a screen reader. After `g`, the key that opens
 * the section shows beside its name.
 */
export function NavLink({
  place,
  icon,
  label,
  shortcut,
  badge,
}: {
  place: SectionPlace;
  icon: ReactNode;
  label: string;
  shortcut: string;
  badge?: ReactNode;
}) {
  const pathname = usePathname();
  const { closeDrawer } = useShell();
  return (
    <Link
      href={place.href}
      aria-current={inSection(pathname, place) ? "page" : undefined}
      onClick={closeDrawer}
      className="group/link relative flex h-12 items-center gap-3 rounded-sm px-3 text-sm text-panel-nav-muted outline-none hover:bg-panel-nav-raised/60 hover:text-panel-nav-ink focus-visible:ring-2 focus-visible:ring-panel-brand aria-[current=page]:bg-panel-nav-raised aria-[current=page]:font-semibold aria-[current=page]:text-panel-nav-ink lg:h-10 rail:justify-center rail:px-0"
    >
      <span
        aria-hidden
        className="absolute top-1/2 -left-3 h-5 w-1 -translate-y-1/2 rounded-r-pill bg-panel-brand opacity-0 group-aria-[current=page]/link:opacity-100"
      />
      <Settled />
      {icon}
      <span className="flex min-w-0 flex-1 items-center gap-2 rail:pointer-events-none rail:absolute rail:left-full rail:z-10 rail:ml-3 rail:flex-none rail:rounded-xs rail:bg-panel-raised rail:px-2 rail:py-1 rail:text-xs rail:font-semibold rail:whitespace-nowrap rail:text-panel-ink rail:opacity-0 rail:shadow-panel-overlay rail:ring-1 rail:ring-panel-line rail:group-hover/link:opacity-100 rail:group-focus-visible/link:opacity-100 rail:chord:opacity-100">
        <span className="truncate">{label}</span>
        <Kbd
          aria-hidden
          tone="nav"
          className="ml-auto hidden chord:inline-flex rail:border-panel-control rail:bg-panel-raised rail:text-panel-ink"
        >
          {shortcut}
        </Kbd>
      </span>
      {badge}
    </Link>
  );
}
