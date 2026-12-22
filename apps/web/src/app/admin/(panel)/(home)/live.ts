/*
 * What the board does while it is open (#778), as plain functions: no React, no import, so the
 * browser's part of the board takes them as they are.
 */

/**
 * The order the cards are drawn in. While the reader is on a card (`held`: the pointer over
 * one, or the focus inside one) the cards already on screen keep their places, so nothing moves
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
