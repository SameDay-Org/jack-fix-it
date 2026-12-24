import type { SupportChat, SupportChatPage } from "./api";

// The conversations list and a conversation's own thread both hear where it stands and how much of
// it is unread, each from its own answers (#741). This says which one is right, whatever order
// they land in, and moves the badge's total with it.

/** When an answer was asked and when it landed, on one clock (`tick`): two can overlap. */
export type When = { asked: number; landed: number };

let clock = 0;
/** The next moment of the clock. It orders asks and answers, and is no time of day. */
export const tick = (): number => (clock += 1);

/** A conversation with its unread count, as an answer told it. */
export type Word = When & { chat: SupportChat };

/** A page of the list, with when it came and what the phone worked out since. */
export type ListPage = SupportChatPage &
  Partial<When> & {
    /** The rows a thread has told since, by id. */
    told?: Record<string, When>;
    /** What the API counted unread, as it wrote the page, in conversations the page does not list. */
    elsewhere?: number;
    /** The unread count of those a thread has told of since the page was asked, by id. */
    since?: Record<string, number>;
  };

const STEP = { requested: 0, open: 1, closed: 2 } as const;

/**
 * Whether `word` is to replace what the list says of the conversation:
 * - it only goes from waiting to open to closed, so the one further along is the later one;
 * - both closed: nothing more is written, only read, so the lower count is the later one;
 * - else the one asked after the other had landed. When they overlap nobody can tell which the API
 *   wrote last, and the higher count stays: an unread message is never shown as read, and the next
 *   answer settles it.
 */
function replaces(word: Word, listed: Word): boolean {
  const further = STEP[word.chat.status] - STEP[listed.chat.status];
  const more = word.chat.unread_count - listed.chat.unread_count;
  if (further !== 0) return further > 0;
  if (word.chat.status === "closed") return more < 0;
  if (word.asked > listed.landed) return more !== 0;
  if (listed.asked > word.landed) return false;
  return more > 0;
}

/** The page with each of its rows as the later of its own word and the threads'. */
function foldRows(page: ListPage, words: readonly Word[]): ListPage {
  return words.reduce((kept, word) => {
    const { asked, landed, chat } = word;
    const row = kept.items.find(({ id }) => id === chat.id);
    if (!row) return kept;
    const came = { asked: 0, landed: 0, ...(kept.told?.[chat.id] ?? kept) };
    if (!replaces(word, { ...came, chat: row })) return kept;
    const items = kept.items.map((item) => (item === row ? chat : item));
    // The next word is to come after both: the row's own answer may have been the later one.
    const when = { asked, landed: Math.max(landed, came.landed) };
    return { ...kept, items, told: { ...kept.told, [chat.id]: when } };
  }, page);
}

/** Each conversation listed once: one started meanwhile pushes another onto the next page too. */
function rowsOf(pages: readonly ListPage[]): SupportChat[] {
  const rows = new Map<string, SupportChat>();
  for (const row of pages.flatMap(({ items }) => items))
    if (!rows.has(row.id)) rows.set(row.id, row);
  return [...rows.values()];
}

const unreadIn = (rows: readonly SupportChat[]): number =>
  rows.reduce((sum, row) => sum + row.unread_count, 0);

/**
 * The badge, from one source: the last page, the newest answer that counted every conversation.
 * `landed` is that page before this fold and `last` after it; `earlier` are the pages above it.
 *
 * - Its own rows count as they are now.
 * - A thread that told of another conversation since the page was asked: the API may have counted
 *   anything for it, before or after, so its own count is added and nothing is taken off.
 * - The rest is what the API counted elsewhere, or what the other rows say when that is more.
 *
 * So the badge can be too high until the list's next answer, but no unread message leaves it.
 */
function countUnread(
  landed: ListPage,
  last: ListPage,
  earlier: readonly ListPage[],
  words: readonly Word[],
): ListPage {
  const elsewhere = landed.elsewhere ?? landed.unread_total - unreadIn(landed.items);
  const isElsewhere = (id: string) => last.items.every((own) => own.id !== id);
  const rows = rowsOf(earlier).filter(({ id }) => isElsewhere(id));
  const since = new Map(Object.entries(landed.since ?? {}).filter(([id]) => isElsewhere(id)));
  for (const { chat, landed: heard } of words) {
    if (heard <= (landed.asked ?? 0) || !isElsewhere(chat.id)) continue;
    since.set(chat.id, (rows.find(({ id }) => id === chat.id) ?? chat).unread_count);
  }
  const told = [...since.values()].reduce((sum, count) => sum + count, 0);
  const others = unreadIn(rows.filter(({ id }) => !since.has(id)));
  const unread_total = unreadIn(last.items) + told + Math.max(elsewhere, others);
  const same =
    landed.elsewhere === elsewhere &&
    landed.unread_total === unread_total &&
    since.size === Object.keys(landed.since ?? {}).length &&
    [...since].every(([id, count]) => landed.since?.[id] === count);
  return same ? last : { ...last, elsewhere, since: Object.fromEntries(since), unread_total };
}

/**
 * The list with the threads' words in it: each row, and the badge's total on the last page
 * (`countUnread`). The same pages when nothing changes, so folding again is harmless.
 */
export function foldWords(pages: ListPage[], words: readonly Word[]): ListPage[] {
  const folded = pages.map((page) => foldRows(page, words));
  const landed = pages.at(-1);
  const last = folded.pop();
  if (!landed || !last) return pages;
  folded.push(countUnread(landed, last, folded, words));
  return folded.some((page, n) => page !== pages[n]) ? folded : pages;
}
