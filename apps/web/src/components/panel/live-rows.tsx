"use client";

import type { ReactNode } from "react";

/**
 * Marks the rows that arrive in a list after the page did (`data-new`), which is what makes a
 * row fade in tinted. A row counts as new when it is added under the same address: a refresh
 * brought it. A row that only moved, and the rows of another tab, filter or page (the address
 * changed), are not new.
 */
export function markNewRows(records: MutationRecord[], seen: { href: string }, href: string): void {
  if (href !== seen.href) {
    seen.href = href;
    return;
  }
  const removed = new Set<Node>(records.flatMap((record) => [...record.removedNodes]));
  for (const record of records) {
    for (const added of record.addedNodes) {
      if (added instanceof HTMLElement && !removed.has(added)) markNew(added);
    }
  }
}

/** The mark lasts as long as the run it starts: a row React moves later does not fade in twice. */
function markNew(row: HTMLElement): void {
  row.dataset.new = "";
  const done = (event: Event): void => {
    if (event.target !== row) return; // a run of something inside the row
    row.removeEventListener("animationend", done);
    delete row.dataset.new;
  };
  row.addEventListener("animationend", done);
}

/** Watches a list's own rows from the moment it is on the page until it leaves. */
function watchRows(list: HTMLElement | null): (() => void) | undefined {
  if (!list) return undefined;
  const seen = { href: window.location.href };
  const observer = new MutationObserver((records) =>
    markNewRows(records, seen, window.location.href),
  );
  observer.observe(list, { childList: true });
  return () => observer.disconnect();
}

/**
 * The list element itself (`ul`, `ol` or `tbody`), watching its own rows. The rows stay server
 * components: this adds one observer per list, not a client component per row.
 */
export function LiveRows({
  as: List = "ul",
  className,
  children,
}: {
  as?: "ul" | "ol" | "tbody";
  className?: string;
  children: ReactNode;
}) {
  return (
    <List ref={watchRows} className={`*:data-new:animate-panel-row ${className ?? ""}`}>
      {children}
    </List>
  );
}
