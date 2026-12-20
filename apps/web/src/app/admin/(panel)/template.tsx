"use client";

import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

/**
 * Each page comes in with a short fade and a 4 px rise. The wrapper is keyed by the page's
 * path, so it is made again on every navigation to another page: a template by itself is made
 * again only when the section changes, not from a list to one of its records. A page that only
 * reads its data again, or changes a filter in its query, does not move. Its `loading.tsx`
 * renders inside the wrapper, so the page that replaces the skeleton does not fade twice.
 */
export default function PanelTemplate({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  return (
    <div key={pathname} className="animate-panel-enter">
      {children}
    </div>
  );
}
