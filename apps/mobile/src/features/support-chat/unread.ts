import type { ThreadMessage } from "@/features/chat/thread";

import type { When } from "./word";

// How many of the team's messages are unread, whatever order the answers land in (#741). Polls,
// history pages and read marks travel at the same time, and each brings the count of the moment
// the API wrote it: the last one to land is not always the last one written. What holds in any
// order is that the read position and the messages only move forward, and closed is for good.

/** The answers behind the unread count held: when the one that told it was asked and landed. */
export type Told = When & {
  /** When the last page that told the count landed: a mark asked before cannot overrule it. */
  page: number;
  /** The last of them ended at the newest message: every unread one it counted is held. */
  whole: boolean;
  /** The furthest message the API confirmed as read. */
  readUpTo?: string;
};

type Counted = { messages: readonly ThreadMessage[]; unreadCount: number; told: Told };

/** The team's messages held after this one: all that can be unread once it is read. */
function newerThan(messages: readonly ThreadMessage[], id: string | undefined): number {
  const index = messages.findIndex((message) => message.id === id);
  // Not held: it says nothing of what is.
  if (index === -1) return Infinity;
  return messages.slice(0, index).filter(({ sender }) => sender !== "me").length;
}

/**
 * The count as a page tells it. `whole`: the page ends at the newest message, all of them in
 * `messages` by now. It may have been written before a mark that was confirmed meanwhile, so what
 * that mark read does not count again. A page with more after it, or one of the history, counts
 * messages that are not held: its count stays as it is until a whole one tells.
 */
export function toldByPage(
  held: Told | undefined,
  messages: readonly ThreadMessage[],
  count: number,
  whole: boolean,
  when: When,
): Pick<Counted, "unreadCount" | "told"> {
  const readUpTo = held?.readUpTo;
  return {
    unreadCount: whole ? Math.min(count, newerThan(messages, readUpTo)) : count,
    told: {
      ...when,
      page: when.landed,
      whole,
      ...(readUpTo === undefined ? {} : { readUpTo }),
    },
  };
}

/**
 * The thread once the API confirmed the read position `upTo`, with the count it answered:
 *
 * - no page told one since the mark was asked: the mark knew every message the thread knows, and
 *   its count is the newest word;
 * - one did: the count may miss what they brought, so it is not taken. The messages held after
 *   `upTo` are what is left, when the thread holds all that was counted; if not, the count stays.
 *
 * Nothing when a further position is confirmed already: this answer is the older one.
 */
export function toldByMark<T extends Counted>(
  thread: T,
  upTo: string,
  count: number,
  when: When,
): T | undefined {
  const { messages, told, unreadCount } = thread;
  const left = newerThan(messages, upTo);
  if (newerThan(messages, told.readUpTo) < left) return undefined;
  const since = told.page > when.asked;
  return {
    ...thread,
    unreadCount: !since ? count : told.whole ? Math.min(unreadCount, left) : unreadCount,
    told: {
      ...told,
      ...(left === Infinity ? {} : { readUpTo: upTo }),
      asked: since ? told.asked : when.asked,
      landed: when.landed,
    },
  };
}
