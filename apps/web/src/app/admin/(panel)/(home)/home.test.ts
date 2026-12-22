import { describe, expect, it } from "vitest";

import {
  boardState,
  CARD_HREF,
  documentTitle,
  markerOf,
  SHOWN_KEYS,
  shownCards,
  spanOf,
  total,
} from "./home";
import { answer, card, failed, item, minutesAgo, NOW, quiet } from "./home-test-helpers";

const busy = (count: number) => card("requests_waiting", { count, items: [item("r1")] });

describe("the cards the board draws (#778)", () => {
  it("are the ones it knows that answered, in the API's order", () => {
    const board = answer([
      card("support_open", { count: 1 }),
      failed("requests_stalled"),
      card("chats_waiting", { count: 3 }),
      card("requests_waiting", { count: 2 }),
    ]);

    expect(shownCards(board).map((shown) => shown.key)).toEqual([
      "support_open",
      "requests_waiting",
    ]);
  });

  it("know six cards, each with the list its See all opens, in the API's order", () => {
    expect(SHOWN_KEYS).toEqual([
      "requests_waiting",
      "followups_due",
      "pros_pending",
      "documents_review",
      "disputes_open",
      "support_open",
    ]);
    expect(Object.values(CARD_HREF).every((href) => href.startsWith("/admin/"))).toBe(true);
  });
});

describe("the board's state (#778)", () => {
  it("is all clear when every card it knows answered and nothing waits", () => {
    expect(boardState(quiet())).toBe("all-clear");
  });

  it("shows its cards when something waits", () => {
    const board = quiet();
    board.cards[0] = busy(1);
    expect(boardState(board)).toBe("cards");
  });

  it("is never all clear while a card it knows could not be read: what it holds is unknown", () => {
    const board = quiet();
    board.cards[2] = failed("followups_due");
    expect(boardState(board)).toBe("cards");
  });

  it("is unreadable when no card it knows could be read", () => {
    expect(boardState(answer([failed("requests_waiting"), failed("chats_waiting")]))).toBe(
      "unreadable",
    );
  });

  it("is all clear when the API sends no card the board knows and none failed", () => {
    expect(boardState(answer([failed("chats_waiting")]))).toBe("all-clear");
    expect(boardState(answer([]))).toBe("all-clear");
  });
});

describe("the total and the tab's title (#778)", () => {
  it("adds up the counts", () => {
    expect(total([busy(4), card("support_open", { count: 3 })])).toBe(7);
    expect(total([])).toBe(0);
  });

  it("put the count first while something waits, and nothing when it is zero", () => {
    expect(documentTitle(7, "John Got It Operations")).toBe("(7) John Got It Operations");
    expect(documentTitle(0, "John Got It Operations")).toBe("John Got It Operations");
  });
});

describe("a row's marker (#778)", () => {
  const target = card("requests_waiting", { target_seconds: 900 });
  const now = NOW.getTime();

  it("is new until the row has waited longer than its card's target, then urgent", () => {
    expect(markerOf(item("a", { badge: "new", created_at: minutesAgo(14) }), target, now)).toBe(
      "new",
    );
    expect(markerOf(item("a", { badge: "new", created_at: minutesAgo(15) }), target, now)).toBe(
      "new",
    );
    expect(markerOf(item("a", { badge: "new", created_at: minutesAgo(16) }), target, now)).toBe(
      "urgent",
    );
  });

  it("turns urgent with time even when the API's badge still said new", () => {
    const row = item("a", { badge: "new", created_at: minutesAgo(10) });
    expect(markerOf(row, target, now + 6 * 60_000)).toBe("urgent");
  });

  it("counts from the due time when the row has one", () => {
    const row = item("a", { badge: "new", created_at: minutesAgo(600), due_at: minutesAgo(5) });
    expect(markerOf(row, target, now)).toBe("new");
  });

  it("is none on a card with no target, or when the API sends none", () => {
    expect(markerOf(item("a", { badge: null }), target, now)).toBeNull();
    const noTarget = card("documents_review");
    expect(markerOf(item("a", { badge: "urgent" }), noTarget, now)).toBeNull();
  });
});

describe("a length of time (#778)", () => {
  it("is said in its largest whole unit, under a minute as now, whatever its sign", () => {
    expect(spanOf(59_000)).toEqual({ unit: "now", count: 0 });
    expect(spanOf(60_000)).toEqual({ unit: "minutes", count: 1 });
    expect(spanOf(-23 * 60_000)).toEqual({ unit: "minutes", count: 23 });
    expect(spanOf(59 * 60_000 + 59_000)).toEqual({ unit: "minutes", count: 59 });
    expect(spanOf(60 * 60_000)).toEqual({ unit: "hours", count: 1 });
    expect(spanOf(23 * 3_600_000 + 59 * 60_000)).toEqual({ unit: "hours", count: 23 });
    expect(spanOf(49 * 3_600_000)).toEqual({ unit: "days", count: 2 });
  });
});
