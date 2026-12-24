import type { SupportChat } from "../api";
import { foldWords, tick, type ListPage, type Word } from "../word";
import { chat, chatsPage, OPEN, WAITING } from "./helpers";

const open = (unread_count: number): SupportChat => ({ ...OPEN, unread_count });
const closed = (unread_count: number): SupportChat => ({ ...OPEN, status: "closed", unread_count });
const OTHER = chat(1, { unread_count: 4 });

/** The list's answer was asked at 10 and landed at 20. */
const listed = (row: SupportChat, total = row.unread_count + 4): ListPage => ({
  ...chatsPage([row, OTHER], null, total),
  asked: 10,
  landed: 20,
});
const BEFORE = { asked: 1, landed: 2 };
const DURING = { asked: 5, landed: 15 };
const AFTER = { asked: 21, landed: 22 };
const word = (of: SupportChat, when = AFTER): Word => ({ chat: of, ...when });
const said = ([page]: ListPage[]) => ({
  status: page?.items[0]?.status,
  unread: page?.items[0]?.unread_count,
  total: page?.unread_total,
});

describe("the later word on a conversation", () => {
  it("the clock only goes forward", () => {
    const first = tick();
    expect(tick()).toBeGreaterThan(first);
  });

  it.each([
    ["open, after the list", open(1), word(open(0)), open(0)],
    ["open, before the list", open(0), word(open(3), BEFORE), open(0)],
    ["open, with the list: fewer", open(1), word(open(0), DURING), open(1)],
    ["open, with the list: more", open(0), word(open(1), DURING), open(1)],
    ["closed over open, whenever it came", open(0), word(closed(1), BEFORE), closed(1)],
    ["open over closed never", closed(1), word(open(0), AFTER), closed(1)],
    ["open over waiting", WAITING, word(open(0), DURING), open(0)],
    ["both closed: fewer", closed(2), word(closed(1), BEFORE), closed(1)],
    ["both closed: more", closed(1), word(closed(2), AFTER), closed(1)],
  ])("%s", (_case, row, told, kept) => {
    const pages = foldWords([listed(row)], [told]);
    expect(said(pages)).toEqual({
      status: kept.status,
      unread: kept.unread_count,
      total: kept.unread_count + 4,
    });
    // Folded again it is the same list: nothing is written, and nothing moves twice.
    expect(foldWords(pages, [told])).toBe(pages);
  });

  it("a row told by a thread is as old as that word, not as its page", () => {
    const pages = foldWords([listed(open(0))], [word(open(2), { asked: 30, landed: 40 })]);
    expect(said(foldWords(pages, [word(open(0), AFTER)]))).toMatchObject({ unread: 2, total: 6 });
  });
});

it("a word that overlapped the list: the next one is to come after both", () => {
  // The thread's 2 stays over the list's 1. A mark asked before the list landed told 0: the API
  // may have written the list's 1 after it, for one message more.
  const pages = foldWords([listed(open(1))], [word(open(2), { asked: 11, landed: 12 })]);
  expect(said(pages)).toMatchObject({ unread: 2, total: 6 });
  const mark = word(open(0), { asked: 13, landed: 21 });
  expect(said(foldWords(pages, [mark]))).toMatchObject({ unread: 2, total: 6 });
  const later = word(open(1), { asked: 21, landed: 22 });
  expect(said(foldWords(pages, [later]))).toMatchObject({ unread: 1, total: 5 });
});

describe("the badge", () => {
  const SEEN = { asked: 1, landed: 2 };
  const MEANWHILE = { asked: 11, landed: 12 };
  const first: ListPage = { ...chatsPage([open(2)], "2", 9), ...SEEN };
  /** The list's second page, asked at 10: the API counted `total` in all. */
  const second = (total: number): ListPage => ({
    ...chatsPage([OTHER], "3", total),
    asked: 10,
    landed: 20,
  });
  const total = (pages: ListPage[], words: Word[] = []) =>
    foldWords(pages, words).at(-1)?.unread_total;

  it("moves with the last page's own rows, and only with them", () => {
    const pages = foldWords([listed(open(2), 9)], []);
    expect(total(pages)).toBe(9);
    // Two of this one are read; the three of a conversation not listed yet stay.
    expect(total(pages, [word(open(0))])).toBe(7);
  });

  it("is what the API counted, or the rows above when they say more", () => {
    expect(total([first, second(9)])).toBe(9);
    // The API had this one read already, and its row does not know.
    expect(total([first, second(4)])).toBe(6);
  });

  it("a row above that is read: the total may have it read already, and stays until the next answer", () => {
    const pages = foldWords([first, second(7)], []);
    expect(total(pages, [word(open(0))])).toBe(7);
    // The word stays in the badge when its thread is gone from the cache.
    const told = foldWords(pages, [word(open(3))]);
    expect(told.at(-1)?.unread_total).toBe(10);
    expect(foldWords(told, [])).toBe(told);
  });

  it.each([
    ["the row's count had not changed", open(2), 9],
    ["the row had fallen since", open(1), 8],
  ])("read, and written again while the page was on its way: %s", (_case, now, truth) => {
    // The page's 7 are the other conversations': this one was read when the API wrote it.
    expect(total([first, second(7)], [word(now, MEANWHILE)])).toBe(truth);
  });

  it("a conversation that is not listed: what its thread told since the page was asked", () => {
    const page = { ...chatsPage([OTHER], "2", 4), asked: 10, landed: 20 };
    expect(total([page], [word(closed(1), MEANWHILE)])).toBe(5);
    expect(total([page], [word(open(0), MEANWHILE)])).toBe(4);
    expect(total([page], [word(closed(1), BEFORE)])).toBe(4);
    // Then it is listed: it counts once.
    const known = foldWords([page], [word(closed(1), MEANWHILE)]);
    const started = [{ ...known[0]!, items: [closed(1), OTHER] }];
    expect(total(started, [word(closed(1), MEANWHILE)])).toBe(5);
  });

  it("a conversation on two pages counts once", () => {
    const twice: ListPage = { ...second(6), items: [open(2), OTHER] };
    expect(total([first, twice])).toBe(6);
    expect(total([first, twice, { ...second(6), items: [chat(2)] }])).toBe(6);
  });
});
