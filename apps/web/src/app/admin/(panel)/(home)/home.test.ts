import { describe, expect, it } from "vitest";

import {
  CARD_HREF,
  holdsUrgent,
  oldestOverdue,
  markerOf,
  readBoard,
  sectionCounts,
  SHOWN_KEYS,
  spanOf,
  urgentFirst,
} from "./home";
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

  it("know seven cards, each with the list its See all opens, in the API's order", () => {
    expect(SHOWN_KEYS).toEqual([
      "requests_waiting",
      "requests_unattended",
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

  it("give no See all where no list holds every row: the documents, the requests nobody can work", () => {
    expect(CARD_HREF.documents_review).toBeNull();
    expect(CARD_HREF.requests_unattended).toBeNull();
  });

  it("draw what the admin's total counts of the requests nobody can work (#945)", () => {
    const board = quiet();
    board.cards[2] = card("requests_unattended", { count: 4, items: [item("r1")] });
    const { state: shown, cards, waiting } = readBoard(board);
    expect([shown, waiting]).toEqual(["cards", 4]);
    expect(cards.reduce((sum, { count }) => sum + count, 0)).toBe(waiting);
    // Not the queue's badge: its list does not hold them.
    expect(sectionCounts(readBoard(board))).toEqual([["home", 4]]);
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
    board.cards[3] = failed("followups_due");
    expect(readBoard(board)).toMatchObject({ state: "cards", partial: true, waiting: 0 });
  });

  it("is never all clear while a card it does not draw holds something", () => {
    const board = quiet();
    board.cards[8] = card("chats_waiting", { count: 3 });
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

describe("what waits (#778)", () => {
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
});

describe("what the board gives the sidebar's badges (#778)", () => {
  const counts = (board: Parameters<typeof readBoard>[0]) =>
    Object.fromEntries(sectionCounts(readBoard(board)));

  it("gives Home everything that waits, and each section what its own card counts", () => {
    const board = answer([
      busy(4),
      card("followups_due", { count: 2 }),
      card("pros_pending", { count: 5 }),
      card("documents_review", { count: 1 }),
      card("disputes_open", { count: 6 }),
      card("support_open", { count: 3 }),
    ]);
    // Follow-ups has the layout's own badge, and documents have no list of their own.
    expect(counts(board)).toEqual({ home: 21, queue: 4, pros: 5, disputes: 6, support: 3 });
  });

  it("gives none to a section with nothing waiting, or whose card did not answer", () => {
    const board = answer([
      busy(4),
      card("pros_pending"),
      { ...failed("disputes_open"), count: 9 },
      card("chats_waiting", { count: 2 }),
    ]);
    // Home's is the summary's count: every card that answered, drawn or not.
    expect(counts(board)).toEqual({ home: 6, queue: 4 });
  });

  it("gives none at all when nothing waits, or when the board could not be read", () => {
    expect(sectionCounts(readBoard(quiet()))).toEqual([]);
    expect(sectionCounts(readBoard(null))).toEqual([]);
    // No card the board knows answered: what a card it does not know counts is no badge.
    const unknownOnly = answer([failed("support_open"), card("chats_waiting", { count: 2 })]);
    expect(readBoard(unknownOnly)).toMatchObject({ state: "unreadable", waiting: 2 });
    expect(sectionCounts(readBoard(unknownOnly))).toEqual([]);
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

describe("the board's order (#778 AC1)", () => {
  const now = NOW.getTime();
  const DAY = 86_400;

  it("puts the cards that hold an urgent row first, the API's order inside each group", () => {
    const cards = [
      card("requests_waiting", { target_seconds: 900, items: [item("r1", { badge: "new" })] }),
      card("followups_due", { items: [item("f1", { due_at: minutesAgo(600) })] }),
      card("pros_pending", { target_seconds: 2 * DAY, items: [item("p1", { badge: "urgent" })] }),
      card("documents_review"),
      // A day and an hour: the API's badge said new when it answered, the clock says urgent.
      card("disputes_open", {
        target_seconds: DAY,
        items: [item("d1", { badge: "new", created_at: minutesAgo(25 * 60) })],
      }),
      card("support_open", { target_seconds: DAY, items: [item("t1", { badge: "new" })] }),
    ];

    expect(urgentFirst(cards, now).map((shown) => shown.key)).toEqual([
      "pros_pending",
      "disputes_open",
      "requests_waiting",
      "followups_due",
      "documents_review",
      "support_open",
    ]);
  });

  it("keeps the API's order when no card holds an urgent row", () => {
    const cards = [card("support_open", { count: 1 }), card("requests_waiting", { count: 2 })];
    expect(urgentFirst(cards, now)).toEqual(cards);
  });

  it("counts a row past its target further down than the five rows a card shows", () => {
    // The tickets open newest first: the one that has waited longest is not among the rows.
    const tickets = card("support_open", {
      count: 8,
      target_seconds: DAY,
      oldest_at: minutesAgo(25 * 60),
      items: [item("t1", { badge: "new" })],
    });
    expect(holdsUrgent(tickets, now)).toBe(true);
    expect(holdsUrgent({ ...tickets, oldest_at: minutesAgo(23 * 60) }, now)).toBe(false);
    // What the card's head says: its oldest row, shown or not, is past the target.
    expect(oldestOverdue(tickets, now)).toBe(true);
    expect(oldestOverdue({ ...tickets, oldest_at: minutesAgo(23 * 60) }, now)).toBe(false);
  });

  it("never counts a card with no target, however overdue, or an empty one", () => {
    const followups = card("followups_due", {
      oldest_at: minutesAgo(600),
      items: [item("f1", { due_at: minutesAgo(600) })],
    });
    expect(holdsUrgent(followups, now)).toBe(false);
    expect(oldestOverdue(followups, now)).toBe(false);
    expect(holdsUrgent(card("requests_waiting", { target_seconds: 900 }), now)).toBe(false);
    expect(oldestOverdue(card("requests_waiting", { target_seconds: 900 }), now)).toBe(false);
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
