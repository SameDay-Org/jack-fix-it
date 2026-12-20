"use client";

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { useShellSlots } from "@/components/panel/shell-slots";

import { inSection, type SectionPlace } from "./section";

export type Crumb = SectionPlace & { label: string };

/**
 * Where the reader is, in the top bar: the section, and under it the record the page named
 * (`PanelCrumb`). On the section's own page its name is the page; on a record it is the way
 * back. Long names are cut with an ellipsis: the page's heading has them in full.
 */
export function Breadcrumbs({ label, sections }: { label: string; sections: Crumb[] }) {
  const pathname = usePathname();
  const { crumb } = useShellSlots();
  const section = sections.find((candidate) => inSection(pathname, candidate));
  if (!section) return <div className="min-w-0 flex-1" />;
  const atSection = pathname === section.href;

  return (
    <nav aria-label={label} className="min-w-0 flex-1">
      <ol className="flex min-w-0 items-center gap-1 text-sm">
        <li className="min-w-0 shrink-0">
          {atSection ? (
            <span aria-current="page" className="font-semibold text-panel-ink">
              {section.label}
            </span>
          ) : (
            <Link
              href={section.href}
              className="-mx-2 inline-flex h-12 items-center rounded-xs px-2 text-panel-muted outline-none hover:text-panel-ink hover:underline lg:h-10 focus-visible:ring-2 focus-visible:ring-panel-brand-ink"
            >
              {section.label}
            </Link>
          )}
        </li>
        {!atSection && crumb ? (
          <li className="flex min-w-0 items-center gap-1">
            <ChevronRight aria-hidden className="size-4 shrink-0 text-panel-muted" />
            <span aria-current="page" className="truncate font-semibold text-panel-ink">
              {crumb}
            </span>
          </li>
        ) : null}
      </ol>
    </nav>
  );
}
