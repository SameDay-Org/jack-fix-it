"use client";

import { Fragment, type ReactNode, useEffect, useRef, useState } from "react";

import { heldOrder } from "./live";

export type CardSlot = { id: string; node: ReactNode };

const same = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((id, at) => id === b[at]);

/**
 * The cards' box takes no part in the browser's scroll anchoring. A card that changes place is
 * moved, not drawn again, so the browser took the card the reader was on as its anchor and
 * scrolled the page after it: by a row of cards, or to the top (measured in Edge: scrollY
 * 420 -> 25 at 1280 px, 1300 -> 0 at 390 px). The page stays where the reader left it.
 */
export const NO_SCROLL_ANCHOR = "[overflow-anchor:none]";

/** Whether `target` is the cards' own box or something in it. */
const inside = (board: Element, target: EventTarget | null) =>
  target instanceof Node && board.contains(target);

/**
 * The board's cards in the order the page asks for (the urgent ones first), except that the
 * order on screen holds while the reader is on the cards (#778 AC3):
 * - the pointer is over one, or in the room between two, on its way to the next (a card must
 *   not jump away just before the pointer reaches it);
 * - or the focus is inside one and the browser shows it: a key put it there. A click leaves the
 *   focus on a row too (Ctrl+click opens it in another tab), with no ring: that one holds
 *   nothing, or the board would keep its order until the next click somewhere else.
 * The new order is drawn once the reader has left the cards. The cards come drawn from the
 * page: this only places them, in the document's order, so Tab follows what is seen.
 */
export function CardOrder({ cards, className }: { cards: readonly CardSlot[]; className: string }) {
  const wanted = cards.map((card) => card.id);
  const grid = useRef<HTMLDivElement>(null);
  const [over, setOver] = useState(false);
  const [within, setWithin] = useState(false);
  const [shown, setShown] = useState<readonly string[]>(wanted);
  const order = heldOrder(shown, wanted, over || within);
  // What is drawn is kept as it is drawn (a state that follows the props): a hold starts from it.
  if (!same(order, shown)) setShown(order);

  // A row that leaves the board while it has the focus takes the focus with it, and no blur
  // event says so: each time the page draws its cards again the hold is checked against where
  // the focus really is, or the board would keep an old order for good.
  useEffect(() => {
    if (within && !grid.current?.contains(document.activeElement)) setWithin(false);
  }, [within, cards]);

  const nodes = new Map(cards.map((card) => [card.id, card.node]));
  return (
    <div
      ref={grid}
      className={`${className} ${NO_SCROLL_ANCHOR}`}
      onPointerOver={() => setOver(true)}
      onPointerOut={(event) => {
        if (!inside(event.currentTarget, event.relatedTarget)) setOver(false);
      }}
      onFocus={(event) => setWithin(event.target.matches(":focus-visible"))}
      onBlur={(event) => {
        const board = event.currentTarget;
        // The focus went to another card, or the window lost it and the reader's place is
        // still here (the document's focus has not moved): the hold goes on.
        if (inside(board, event.relatedTarget) || inside(board, document.activeElement)) return;
        setWithin(false);
      }}
    >
      {order.map((id) => (
        <Fragment key={id}>{nodes.get(id)}</Fragment>
      ))}
    </div>
  );
}
