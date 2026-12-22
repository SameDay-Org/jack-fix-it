// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { CardOrder } from "./card-order";

// React's act() expects to be told it runs in a test.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let host: HTMLDivElement;
let outside: HTMLButtonElement;

/** The cards as the page gives them, in the order it wants: each a region with a link in it. */
const draw = (...ids: string[]) =>
  act(async () =>
    root.render(
      createElement(CardOrder, {
        className: "grid",
        cards: ids.map((id) => ({
          id,
          node: createElement(
            "section",
            { "data-card": id },
            createElement("a", { href: `/admin/${id}` }, id),
          ),
        })),
      }),
    ),
  );
const order = () =>
  [...host.querySelectorAll("[data-card]")].map((card) => card.getAttribute("data-card"));
const link = (id: string) => host.querySelector<HTMLAnchorElement>(`[data-card="${id}"] a`);
const grid = () => host.querySelector(".grid");
const pointer = (
  type: "pointerover" | "pointerout",
  on: Element | null,
  to: Element | null = null,
) =>
  act(async () => {
    on?.dispatchEvent(new MouseEvent(type, { bubbles: true, relatedTarget: to }));
  });
const focus = (on: HTMLElement | null) => act(async () => on?.focus());

beforeEach(() => {
  host = document.createElement("div");
  outside = document.createElement("button");
  document.body.append(host, outside);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  outside.remove();
});

describe("the board's cards, placed (#778)", () => {
  it("are drawn in the order the page wants, and moved, never drawn again, when it changes", async () => {
    await draw("a", "b", "c");
    expect(order()).toEqual(["a", "b", "c"]);
    expect(grid()?.className).toBe("grid");
    const b = link("b");

    await draw("c", "a", "b");
    expect(order()).toEqual(["c", "a", "b"]);
    expect(link("b")).toBe(b);
  });

  it("hold their order while the pointer is over a card: nothing moves under the cursor", async () => {
    await draw("a", "b", "c");
    await pointer("pointerover", link("b"));
    await draw("c", "a", "b");
    expect(order()).toEqual(["a", "b", "c"]);

    // From one card to the next, the hold goes on.
    await pointer("pointerout", link("b"), link("c"));
    expect(order()).toEqual(["a", "b", "c"]);

    // The pointer leaves the cards: the wanted order is drawn.
    await pointer("pointerout", link("c"), document.body);
    expect(order()).toEqual(["c", "a", "b"]);
  });

  it("let go in the room between two cards, and when the pointer leaves the window", async () => {
    await draw("a", "b", "c");
    await pointer("pointerover", link("a"));
    await draw("b", "a", "c");
    await pointer("pointerover", grid());
    expect(order()).toEqual(["b", "a", "c"]);

    await pointer("pointerover", link("a"));
    await draw("c", "b", "a");
    await pointer("pointerout", link("a"), null);
    expect(order()).toEqual(["c", "b", "a"]);
  });

  it("hold their order while the focus is inside a card, from one card to another too", async () => {
    await draw("a", "b", "c");
    await focus(link("b"));
    await draw("c", "a", "b");
    expect(order()).toEqual(["a", "b", "c"]);

    await focus(link("c"));
    expect(order()).toEqual(["a", "b", "c"]);

    await focus(outside);
    expect(order()).toEqual(["c", "a", "b"]);
  });

  it("drop a card that left and add a new one at the end during a hold", async () => {
    await draw("a", "b", "c");
    await focus(link("c"));
    await draw("d", "c", "a");
    expect(order()).toEqual(["a", "c", "d"]);
  });

  it("let go when the focused row leaves the board: no blur event says it did", async () => {
    await draw("a", "b", "c");
    await focus(link("b"));
    await draw("c", "a");
    expect(order()).toEqual(["c", "a"]);
  });
});
