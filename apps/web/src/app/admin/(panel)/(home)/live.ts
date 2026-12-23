/*
 * What the board does while it is open (#778), as plain functions: no React, no import, so the
 * browser's part of the board takes them as they are.
 */

/** Where the open board reads its data: the panel's own route handler (home/data/route.ts). */
export const HOME_DATA_PATH = "/admin/home/data";

/** How long the count is off the tab's title when it blinks. */
export const BLINK_MS = 1000;

/** How long a row that left the board takes to close: panel.css runs it (`panel-row-close`). */
export const ROW_LEAVE_MS = 180;

/** How long a row that arrived stays marked as new: the kit's new-row run (`panel-row`). */
export const ROW_NEW_MS = 1600;

/** How often the board counts its ages again between two reads (#778 AC5). */
export const AGE_TICK_MS = 30_000;

/** The least time between two announcements of what waits to a screen reader (#778). */
export const ANNOUNCE_MS = 10_000;

/** Whether two lists hold the same things in the same order. */
export function sameOrder<Key>(a: readonly Key[], b: readonly Key[]): boolean {
  return a.length === b.length && a.every((key, at) => key === b[at]);
}

/**
 * The order the cards are drawn in. While the reader is on the cards (`held`: the pointer over
 * them, or the focus inside one) the cards already on screen keep their places, so nothing moves
 * under the cursor: a card that left is gone, a new one joins at the end. Otherwise it is the
 * order the board wants.
 */
export function heldOrder<Key>(
  shown: readonly Key[],
  wanted: readonly Key[],
  held: boolean,
): readonly Key[] {
  if (!held) return wanted;
  const kept = shown.filter((key) => wanted.includes(key));
  return [...kept, ...wanted.filter((key) => !kept.includes(key))];
}

/** A card's rows as they are drawn: in this order, these just arrived, these are on their way out. */
export type RowsDrawn<Id> = {
  order: readonly Id[];
  entered: readonly Id[];
  leaving: readonly Id[];
};

/**
 * The rows to draw now that the card holds `now` (#778 AC3). A row that was not drawn arrives;
 * a row the card no longer holds stays where it was while it closes; one that comes back in
 * that time simply stays. When nothing moves (`moves` false: Reduce Motion), the rows are
 * `now`, at once. The same object when the card holds what is drawn.
 */
export function rowsAfter<Id>(
  drawn: RowsDrawn<Id>,
  now: readonly Id[],
  moves: boolean,
): RowsDrawn<Id> {
  const held = drawn.order.filter((id) => !drawn.leaving.includes(id));
  if (sameOrder(held, now)) return drawn;
  if (!moves) return { order: now, entered: [], leaving: [] };
  const order = [...now];
  drawn.order.forEach((id, at) => {
    if (now.includes(id)) return;
    // After the nearest row that was above it and is still drawn; first when there is none.
    const above = drawn.order.slice(0, at).findLast((other) => order.includes(other));
    order.splice(above === undefined ? 0 : order.indexOf(above) + 1, 0, id);
  });
  return {
    order,
    entered: now.filter((id) => !drawn.order.includes(id) || drawn.entered.includes(id)),
    leaving: order.filter((id) => !now.includes(id)),
  };
}

/** After a run: first the rows on their way out are gone, then an arrival is a row like any other. */
export function rowsSettled<Id>(drawn: RowsDrawn<Id>): RowsDrawn<Id> {
  if (drawn.leaving.length === 0) return { ...drawn, entered: [] };
  const order = drawn.order.filter((id) => !drawn.leaving.includes(id));
  return { ...drawn, order, leaving: [] };
}
