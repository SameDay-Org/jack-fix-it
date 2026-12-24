import { queryOptions, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useCallback, useEffect } from "react";

import { ApiError, apiGet, apiPost, type GetResponse } from "@/api";
import type { Thread } from "@/features/chat/thread";
import {
  changeThread,
  keepSent,
  readThread,
  readUnlessGone,
  useOlderPages,
  useThread,
  type OlderPages,
} from "@/features/chat/threadApi";

import {
  closedInList,
  closeHeld,
  isActive,
  keepInList,
  supportThreadQueryKey,
  type SupportChat,
} from "./api";
import { toldByMark, toldByPage, type Told } from "./unread";
import { tick, type When } from "./word";

export { supportThreadQueryKey };

type SupportThreadPage = GetResponse<"/v1/support/chats/{chat_id}/messages">;
/** One message as the pro sees it: theirs (`me`) or the team's, whoever wrote it. */
export type SupportMessage = SupportThreadPage["items"][number];

/** A conversation's messages as any chat's thread holds them, with the conversation itself. */
export type SupportThread = Thread<SupportMessage> & {
  /** Its subject and where it stands: from the newest page read, or any page that says closed. */
  chat: SupportChat;
  /**
   * The newest messages were read, to the last one, with the conversation closed: nothing can
   * follow them. A closing told by an older page, or by a page with more after it, still owes that
   * read, for what the team wrote last.
   */
  ended: boolean;
  /** What the answers so far say of `unreadCount`: no older one takes it back (`./unread`). */
  told: Told;
};

const MESSAGES = "/v1/support/chats/{chat_id}/messages";

const isClosed = (chat: SupportChat): boolean => !isActive(chat);

/** Whether the thread held says closed: read now, where a render may be behind it. */
export function isThreadClosed(client: QueryClient, chatId: string, generation: number): boolean {
  const thread = client.getQueryData<SupportThread>(supportThreadQueryKey(chatId, generation));
  return thread !== undefined && isClosed(thread.chat);
}

/**
 * The conversation as the API has it now (`readThread`). Every page says where the conversation
 * stands; the last one read is the newest word on it, except that closed is for good. A read of
 * several pages closes the thread at the first page that says so (`closeHeld`), even if the next
 * one is slow or never comes: the next poll reads the rest. A read that says open can land after an
 * older page, or the list, told of the closing: it is the older word, so it brings its messages and
 * nothing else.
 */
export const supportThreadQueryOptions = (
  client: QueryClient,
  chatId: string,
  generation: number,
) => {
  const queryKey = supportThreadQueryKey(chatId, generation);
  return queryOptions({
    queryKey,
    queryFn: async ({ signal }): Promise<SupportThread> => {
      const pinned = { auth: true, signal, generation, params: { chat_id: chatId } } as const;
      // Every read asks for at least one page, so it is always set by the time it is used.
      let last!: SupportThreadPage;
      let when!: When;
      const thread = await readUnlessGone(client, queryKey, generation, () =>
        readThread<SupportMessage>(
          () => client.getQueryData<SupportThread>(queryKey),
          async (query) => {
            const asked = tick();
            last = await apiGet(MESSAGES, query ? { ...pinned, query } : pinned);
            when = { asked, landed: tick() };
            if (isClosed(last.chat)) closeHeld(client, generation, last.chat, when);
            return last;
          },
        ),
      );
      const held = client.getQueryData<SupportThread>(queryKey);
      if (held && isClosed(held.chat) && !isClosed(last.chat)) {
        const { chat, unreadCount, told } = held;
        return { ...thread, chat, unreadCount, told, ended: false };
      }
      // The first read of a thread can be the older word too: the list told of the closing meanwhile.
      const closed = isClosed(last.chat) ? undefined : closedInList(client, chatId, generation);
      if (closed) last = { ...last, chat: closed, unread_count: closed.unread_count };
      const whole = !last.more_after && !closed;
      return {
        ...thread,
        ...toldByPage(held?.told, thread.messages, last.unread_count, whole, when),
        chat: last.chat,
        ended: isClosed(last.chat) && whole,
      };
    },
    retry: false,
  });
};

/** No message and no state can follow: nothing asks again. */
const isSettled = ({ ended }: SupportThread): boolean => ended;

/**
 * One conversation, kept fresh while it is on screen (`useThread`) until the team closes it and its
 * last messages are read.
 */
export function useSupportThread(chatId: string, { enabled = true } = {}) {
  return useThread((client, generation) => supportThreadQueryOptions(client, chatId, generation), {
    enabled,
    settled: isSettled,
  });
}

/**
 * A page of the conversation's history. One that says the team closed it closes it at once, even
 * when its messages have no place in the thread any more; open or waiting is the newest read's to
 * say.
 */
export async function readOlderSupport(
  client: QueryClient,
  chatId: string,
  generation: number,
  cursor: string,
): Promise<SupportThreadPage> {
  const asked = tick();
  const page = await apiGet(MESSAGES, {
    auth: true,
    generation,
    params: { chat_id: chatId },
    query: { cursor },
  });
  if (isClosed(page.chat)) closeHeld(client, generation, page.chat, { asked, landed: tick() });
  return page;
}

/** The conversation's older messages, a page at a time (`useOlderPages`). */
export function useOlderSupportMessages(chatId: string, generation: number): OlderPages {
  const client = useQueryClient();
  const ask = useCallback(
    (id: string, session: number, cursor: string) => readOlderSupport(client, id, session, cursor),
    [client],
  );
  return useOlderPages(chatId, generation, supportThreadQueryKey, ask);
}

/**
 * Sends one message for the session it was typed in; the stored one is in the thread at once. Once
 * the thread held says closed nothing is asked: a message that was waiting its turn, or a press the
 * screen had not redrawn for, is refused here as the API would.
 */
export async function sendSupportMessage(
  client: QueryClient,
  chatId: string,
  body: string,
  generation: number,
): Promise<SupportMessage> {
  if (isThreadClosed(client, chatId, generation)) throw new ApiError(409, "support_chat_closed");
  const message = await apiPost(
    MESSAGES,
    { body },
    { auth: true, generation, params: { chat_id: chatId } },
  );
  await keepSent(client, supportThreadQueryKey(chatId, generation), generation, message);
  return message;
}

/**
 * The conversation takes no message now: the team closed it, or has not accepted it (409). Either
 * way the thread the screen holds is behind, and is asked for again.
 */
export const isNotOpen = (error: ApiError): boolean => error.status === 409;

/**
 * Moves the pro's read position up to `upTo`. The thread takes the count the API answers with
 * unless a page told a newer one while the mark was on its way (`toldByMark`).
 */
export async function markSupportRead(
  client: QueryClient,
  chatId: string,
  upTo: string,
  generation: number,
): Promise<number> {
  const queryKey = supportThreadQueryKey(chatId, generation);
  const asked = tick();
  const { unread_count: unread } = await apiPost(
    "/v1/support/chats/{chat_id}/read",
    { up_to: upTo },
    { auth: true, generation, params: { chat_id: chatId } },
  );
  const when = { asked, landed: tick() };
  changeThread<SupportThread>(client, queryKey, generation, (thread) =>
    toldByMark(thread, upTo, unread, when),
  );
  keepInList(client, generation);
  return unread;
}

/**
 * What the thread's reads learn goes into the list the pro goes back to (`keepInList`): where the
 * conversation stands and what is still unread in it.
 */
export function useKeepInList(thread: SupportThread | undefined, generation: number): void {
  const client = useQueryClient();
  const told = thread?.told;
  useEffect(() => {
    if (told) keepInList(client, generation);
  }, [client, generation, told]);
}
