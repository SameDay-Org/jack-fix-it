import { queryOptions, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useCallback, useEffect } from "react";

import { ApiError, apiGet, apiPost, type GetResponse } from "@/api";
import type { Thread } from "@/features/chat/thread";
import {
  changeThread,
  keepSent,
  keepUnread,
  readThread,
  readUnlessGone,
  useOlderPages,
  useThread,
  type OlderPages,
} from "@/features/chat/threadApi";

import { keepInList, type SupportChat } from "./api";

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
};

const MESSAGES = "/v1/support/chats/{chat_id}/messages";

const isClosed = (chat: SupportChat): boolean => chat.status === "closed";

/**
 * One conversation's thread as the session that opened it sees it: the generation is part of the
 * key and pins every call. The key names ids only, never a subject.
 */
export const supportThreadQueryKey = (chatId: string, generation: number) =>
  ["support-chat", chatId, generation] as const;

/**
 * Closes the thread held as soon as any page says the team closed the conversation: closed is for
 * good, and no message can be sent from then on, whatever is still to be read (`changeThread`). It
 * takes the unread count that came with it: the list behind hears this write as news
 * (`useKeepInList`), and an older count would show the team's last messages as read.
 */
function closeHeld(client: QueryClient, generation: number, chat: SupportChat): void {
  changeThread<SupportThread>(
    client,
    supportThreadQueryKey(chat.id, generation),
    generation,
    (thread) =>
      isClosed(thread.chat) ? undefined : { ...thread, chat, unreadCount: chat.unread_count },
  );
}

/** Whether the thread held says closed: read now, where a render may be behind it. */
export function isThreadClosed(client: QueryClient, chatId: string, generation: number): boolean {
  const thread = client.getQueryData<SupportThread>(supportThreadQueryKey(chatId, generation));
  return thread !== undefined && isClosed(thread.chat);
}

/**
 * The conversation as the API has it now (`readThread`). Every page says where the conversation
 * stands; the last one read is the newest word on it, except that closed is for good. A read of
 * several pages closes the thread at the first page that says so (`closeHeld`), even if the next
 * one is slow or never comes: the next poll reads the rest. And a read asked before the closing
 * can land after an older page told of it, and does not open it again.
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
      const thread = await readUnlessGone(client, queryKey, generation, () =>
        readThread<SupportMessage>(
          () => client.getQueryData<SupportThread>(queryKey),
          async (query) => {
            last = await apiGet(MESSAGES, query ? { ...pinned, query } : pinned);
            if (isClosed(last.chat)) closeHeld(client, generation, last.chat);
            return last;
          },
        ),
      );
      const held = client.getQueryData<SupportThread>(queryKey)?.chat;
      return {
        ...thread,
        chat: held && isClosed(held) && !isClosed(last.chat) ? held : last.chat,
        ended: isClosed(last.chat) && !last.more_after,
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
 * The conversation's older messages, a page at a time (`useOlderPages`). An older page that says the
 * team closed it closes it at once, even when its messages have no place in the thread any more;
 * open or waiting is the newest read's to say.
 */
export function useOlderSupportMessages(chatId: string, generation: number): OlderPages {
  const client = useQueryClient();
  const ask = useCallback(
    async (id: string, session: number, cursor: string) => {
      const page = await apiGet(MESSAGES, {
        auth: true,
        generation: session,
        params: { chat_id: id },
        query: { cursor },
      });
      if (isClosed(page.chat)) closeHeld(client, session, page.chat);
      return page;
    },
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

/** Moves the pro's read position up to `upTo`; the thread takes the count the API answers with. */
export async function markSupportRead(
  client: QueryClient,
  chatId: string,
  upTo: string,
  generation: number,
): Promise<number> {
  const { unread_count: unread } = await apiPost(
    "/v1/support/chats/{chat_id}/read",
    { up_to: upTo },
    { auth: true, generation, params: { chat_id: chatId } },
  );
  keepUnread(client, supportThreadQueryKey(chatId, generation), generation, unread);
  return unread;
}

/**
 * What the thread learns goes into the list the pro goes back to (`keepInList`): where the
 * conversation stands and what is still unread in it, as of the thread's own answer (`at`).
 */
export function useKeepInList(
  thread: SupportThread | undefined,
  generation: number,
  at: number,
): void {
  const client = useQueryClient();
  const chat = thread?.chat;
  const unread = thread?.unreadCount;
  useEffect(() => {
    if (chat === undefined || unread === undefined) return;
    keepInList(client, generation, { ...chat, unread_count: unread }, at);
  }, [at, chat, client, generation, unread]);
}
