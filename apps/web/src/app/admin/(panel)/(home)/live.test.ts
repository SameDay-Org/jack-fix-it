import { describe, expect, it } from "vitest";

import { heldOrder, type RowsDrawn, rowsAfter, rowsSettled, sameOrder } from "./live";

describe("the order the cards are drawn in (#778)", () => {
  it("is the wanted one while the reader is on no card", () => {
    expect(heldOrder(["a", "b", "c"], ["c", "a", "b"], false)).toEqual(["c", "a", "b"]);
  });

  it("holds while the reader is on a card: nothing on screen moves", () => {
    expect(heldOrder(["a", "b", "c"], ["c", "a", "b"], true)).toEqual(["a", "b", "c"]);
  });

  it("lets a card leave and a new one join at the end during a hold", () => {
    expect(heldOrder(["a", "b", "c"], ["d", "c", "a"], true)).toEqual(["a", "c", "d"]);
  });
});

describe("a card's rows as they are drawn (#778 AC3)", () => {
  const still = (order: string[]): RowsDrawn<string> => ({ order, entered: [], leaving: [] });

  it("tells the same rows in the same order from any other list", () => {
    expect(sameOrder(["a", "b"], ["a", "b"])).toBe(true);
    expect(sameOrder(["a", "b"], ["b", "a"])).toBe(false);
    expect(sameOrder(["a", "b"], ["a"])).toBe(false);
    expect(sameOrder([], [])).toBe(true);
  });

  it("changes nothing, not even the object, while the card holds what is drawn", () => {
    const drawn = still(["a", "b"]);
    expect(rowsAfter(drawn, ["a", "b"], true)).toBe(drawn);
    const closing = { order: ["a", "b"], entered: [], leaving: ["b"] };
    expect(rowsAfter(closing, ["a"], true)).toBe(closing);
  });

  it("has a row that was not drawn arrive, where the card holds it", () => {
    expect(rowsAfter(still(["a", "b"]), ["a", "c", "b"], true)).toEqual({
      order: ["a", "c", "b"],
      entered: ["c"],
      leaving: [],
    });
  });

  it("keeps a row the card no longer holds where it was while it closes", () => {
    expect(rowsAfter(still(["a", "b", "c"]), ["a", "c"], true)).toEqual({
      order: ["a", "b", "c"],
      entered: [],
      leaving: ["b"],
    });
    // The first row, and two in a row, keep their places too.
    expect(rowsAfter(still(["a", "b", "c"]), ["c"], true).order).toEqual(["a", "b", "c"]);
    expect(rowsAfter(still(["a", "b"]), ["c", "b"], true)).toEqual({
      order: ["a", "c", "b"],
      entered: ["c"],
      leaving: ["a"],
    });
  });

  it("keeps an arrival new, and a row on its way out closing, when the card changes again", () => {
    const drawn = { order: ["a", "b", "c"], entered: ["a"], leaving: ["b"] };
    expect(rowsAfter(drawn, ["d", "a", "c"], true)).toEqual({
      order: ["d", "a", "b", "c"],
      entered: ["d", "a"],
      leaving: ["b"],
    });
  });

  it("lets a row that comes back while it closes simply stay", () => {
    const drawn = { order: ["a", "b"], entered: [], leaving: ["b"] };
    expect(rowsAfter(drawn, ["a", "b"], true)).toEqual(still(["a", "b"]));
  });

  it("is what the card holds, at once, when nothing moves (Reduce Motion)", () => {
    expect(rowsAfter(still(["a", "b"]), ["c", "a"], false)).toEqual(still(["c", "a"]));
  });

  it("settles in two steps: the rows on their way out go, then the arrivals are rows like any other", () => {
    const drawn = { order: ["a", "c", "b"], entered: ["c"], leaving: ["a"] };
    const gone = rowsSettled(drawn);
    expect(gone).toEqual({ order: ["c", "b"], entered: ["c"], leaving: [] });
    expect(rowsSettled(gone)).toEqual(still(["c", "b"]));
  });
});
