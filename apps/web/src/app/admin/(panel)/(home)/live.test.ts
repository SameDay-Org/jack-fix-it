import { describe, expect, it } from "vitest";

import { heldOrder } from "./live";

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
