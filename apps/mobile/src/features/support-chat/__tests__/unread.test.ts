import { toldByMark, toldByPage, type Told } from "../unread";
import { supportMessage } from "./helpers";

/** Newest first: two of the team's, one of mine, one of the team's. */
const NEWEST = supportMessage(1);
const NEW = supportMessage(2);
const MINE = supportMessage(3, { sender: "me" });
const OLD = supportMessage(4);
const HELD = [NEWEST, NEW, MINE, OLD];
const told = (overrides: Partial<Told> = {}): Told => ({
  asked: 10,
  landed: 11,
  page: 11,
  whole: true,
  ...overrides,
});
const thread = (unreadCount: number, overrides: Partial<Told> = {}) => ({
  messages: HELD,
  unreadCount,
  told: told(overrides),
});

/** An answer asked and landed after what the thread holds, or asked before it landed. */
const LATER = { asked: 20, landed: 21 };
const OVERLAP = { asked: 9, landed: 21 };

describe("the count a page tells", () => {
  it("is taken, with when it came", () => {
    const first = toldByPage(undefined, HELD, 2, true, { asked: 1, landed: 2 });
    expect(first).toEqual({
      unreadCount: 2,
      told: { asked: 1, landed: 2, page: 2, whole: true },
    });
    expect(toldByPage(first.told, HELD, 3, false, LATER)).toMatchObject({
      unreadCount: 3,
      told: { ...LATER, page: 21, whole: false },
    });
  });

  it("written before a mark that is confirmed by now: what was read does not count again", () => {
    expect(toldByPage(told({ readUpTo: OLD.id }), HELD, 3, true, LATER).unreadCount).toBe(2);
    expect(toldByPage(told({ readUpTo: NEWEST.id }), HELD, 1, true, LATER).unreadCount).toBe(0);
    // The position stays confirmed.
    expect(toldByPage(told({ readUpTo: OLD.id }), HELD, 3, true, LATER).told.readUpTo).toBe(OLD.id);
  });

  it("stays as it is when messages it counts are not held, or the position read is not", () => {
    expect(toldByPage(told({ readUpTo: NEWEST.id }), HELD, 5, false, LATER).unreadCount).toBe(5);
    expect(toldByPage(told({ readUpTo: "gone" }), HELD, 3, true, LATER).unreadCount).toBe(3);
  });
});

describe("the count a mark answers", () => {
  it("is taken when no page told one since it was asked", () => {
    expect(toldByMark(thread(3), OLD.id, 2, LATER)).toMatchObject({
      unreadCount: 2,
      told: { ...LATER, page: 11, readUpTo: OLD.id },
    });
    // Read further on another phone: the API knows.
    expect(toldByMark(thread(3), OLD.id, 0, LATER)?.unreadCount).toBe(0);
  });

  it("asked before the last page: only what it read stops counting", () => {
    expect(toldByMark(thread(2), OLD.id, 0, OVERLAP)?.unreadCount).toBe(2);
    expect(toldByMark(thread(3), OLD.id, 0, OVERLAP)?.unreadCount).toBe(2);
    expect(toldByMark(thread(3), NEWEST.id, 1, OVERLAP)?.unreadCount).toBe(0);
    // More is unread than the thread holds: nothing here can say which.
    expect(toldByMark(thread(5, { whole: false }), NEWEST.id, 0, OVERLAP)?.unreadCount).toBe(5);
  });

  it("is dropped when a further position is confirmed already", () => {
    const read = thread(0, { readUpTo: NEWEST.id });
    expect(toldByMark(read, OLD.id, 2, LATER)).toBeUndefined();
    expect(toldByMark(read, NEWEST.id, 0, LATER)).toBeDefined();
  });
});
