"use client";

import { Fragment, type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";

import { prefersReducedMotion } from "@/components/panel/count";

import { ROW_LEAVE_MS, ROW_NEW_MS, rowsAfter, type RowsDrawn, rowsSettled } from "./live";

export type RowSlot = { id: string; node: ReactNode };

/** The row's own height, which the runs that open and close it start from or end at. */
const HEIGHT = "--panel-row-height";

/**
 * A card's rows on the open board (#778 AC3), each drawn by the card (a `ListRow`). A row that
 * arrives after the card did opens and runs the kit's new-row tint; a row the card no longer
 * holds closes where it was, out of reach (`inert`), and is then taken away. Under Reduce
 * Motion both are instant: the rows are what the card holds.
 *
 * It is on the page for as long as its card is, rows or not, so the first row of an empty card
 * arrives like any other; with no row it draws nothing. The rows are marked on the list's own
 * children, by their place: the kit's row is not changed for it.
 */
export function CardRows({ rows }: { rows: readonly RowSlot[] }) {
  const list = useRef<HTMLUListElement>(null);
  const [drawn, setDrawn] = useState<RowsDrawn<string>>(() => ({
    order: rows.map((row) => row.id),
    entered: [],
    leaving: [],
  }));
  // What the card last gave, and the rows on their way out as the card last drew them: its
  // rows are a new list each time the card is drawn, never when only a row's run ends here.
  const [last, setLast] = useState<{ given: readonly RowSlot[]; gone: readonly RowSlot[] }>({
    given: rows,
    gone: [],
  });
  const next = rowsAfter(
    drawn,
    rows.map((row) => row.id),
    !prefersReducedMotion(),
  );
  if (next !== drawn) setDrawn(next);
  if (last.given !== rows) {
    const gone = [...last.gone, ...last.given].filter((row) => next.leaving.includes(row.id));
    setLast({ given: rows, gone });
  }

  useEffect(() => {
    if (drawn.leaving.length === 0 && drawn.entered.length === 0) return;
    const timer = window.setTimeout(
      () => setDrawn(rowsSettled),
      drawn.leaving.length > 0 ? ROW_LEAVE_MS : ROW_NEW_MS,
    );
    return () => window.clearTimeout(timer);
  }, [drawn]);

  useLayoutEffect(() => {
    const items = list.current?.children;
    if (!items) return;
    drawn.order.forEach((id, at) => {
      const row = items[at];
      if (!(row instanceof HTMLElement)) return;
      const leaving = drawn.leaving.includes(id);
      const entered = drawn.entered.includes(id);
      // Measured once, before its run starts: a row that leaves while it opens closes from
      // its whole height, not from where the opening had got to.
      if (!leaving && !entered) row.style.removeProperty(HEIGHT);
      else if (!row.style.getPropertyValue(HEIGHT)) {
        row.style.setProperty(HEIGHT, `${row.offsetHeight}px`);
      }
      row.toggleAttribute("inert", leaving);
      row.toggleAttribute("data-leaving", leaving);
      row.toggleAttribute("data-new", entered);
    });
  }, [drawn]);

  if (next.order.length === 0) return null;
  const nodes = new Map([...last.gone, ...rows].map((row) => [row.id, row.node]));
  return (
    <ul
      ref={list}
      className="border-t border-panel-line *:data-leaving:animate-panel-row-close *:data-leaving:overflow-clip *:data-new:animate-panel-row-open *:data-new:overflow-clip"
    >
      {next.order.map((id) => (
        <Fragment key={id}>{nodes.get(id)}</Fragment>
      ))}
    </ul>
  );
}
