import { describe, expect, it } from "vitest";

import { CARD_HREF, documentTitle, markerOf, readBoard, SHOWN_KEYS, spanOf } from "./home";
import { answer, card, failed, item, minutesAgo, NOW, quiet } from "./home-test-helpers";

const busy = (count: number) => card("requests_waiting", { count, items: [item("r1")] });
const state = (board: Parameters<typeof readBoard>[0]) => readBoard(board).state;

describe("the cards the board draws (#778)", () => {
  it("are the ones it knows that answered, in the API's order", () => {
    const board = answer([
      card("support_open", { count: 1 }),
      failed("requests_stalled"),
      card("chats_waiting", { count: 3 }),
      card("requests_waiting", { count: 2 }),
    ]);

    expect(readBoard(board).cards.map((shown) => shown.key)).toEqual([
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
    const lists = Object.values(CARD_HREF).filter((href) => href !== null);
    expect(lists).toHaveLength(5);
    expect(lists.every((href) => href.startsWith("/admin/"))).toBe(true);
  });

  it("give the documents no See all: no list holds every document waiting", () => {
    expect(CARD_HREF.documents_review).toBeNull();
  });
});

describe("the board's state (#778)", () => {
  it("is all clear when every card it knows answered and nothing waits", () => {
    expect(state(quiet())).toBe("all-clear");
  });

  it("shows its cards when something waits", () => {
    const board = quiet();
    board.cards[0] = busy(1);
    expect(state(board)).toBe("cards");
  });

  it("is never all clear while a card it knows could not be read: what it holds is unknown", () => {
    const board = quiet();
    board.cards[2] = failed("followups_due");
    expect(readBoard(board)).toMatchObject({ state: "cards", partial: true, waiting: 0 });
  });

  it("is never all clear while a card it does not draw holds something", () => {
    const board = quiet();
    board.cards[7] = card("chats_waiting", { count: 3 });
    expect(readBoard(board)).toMatchObject({ state: "cards", partial: false, waiting: 3 });
  });

  it("is unreadable when no card it knows could be read, or the read failed", () => {
    expect(state(answer([failed("requests_waiting"), failed("chats_waiting")]))).toBe("unreadable");
    expect(readBoard(null)).toEqual({ state: "unreadable", cards: [], waiting: 0, partial: true });
  });

  it("is all clear when the API sends no card the board knows and none failed", () => {
    expect(state(answer([failed("chats_waiting")]))).toBe("all-clear");
    expect(state(answer([]))).toBe("all-clear");
  });
});

describe("what waits and the tab's title (#778)", () => {
  it("adds up the counts of every card that answered, drawn or not", () => {
    const board = answer([
      busy(4),
      card("support_open", { count: 3 }),
      card("chats_waiting", { count: 2 }),
      { ...failed("disputes_open"), count: 9 },
    ]);
    expect(readBoard(board).waiting).toBe(9);
    expect(readBoard(answer([])).waiting).toBe(0);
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

  it("stays urgent once the API found it urgent, whatever the browser's clock says", () => {
    const row = item("a", { badge: "urgent", created_at: minutesAgo(16) });
    expect(markerOf(row, target, now - 10 * 60_000)).toBe("urgent");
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
