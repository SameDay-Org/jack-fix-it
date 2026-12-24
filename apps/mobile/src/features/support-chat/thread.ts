import { queryOptions, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import { apiGet, apiPost, type ApiError, type GetResponse } from "@/api";
import type { Thread } from "@/features/chat/thread";
import {
  keepSent,
  keepUnread,
  readThread,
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
  /** Its subject and where it stands, from the newest page read. */
  chat: SupportChat;
};

const MESSAGES = "/v1/support/chats/{chat_id}/messages";

/**
 * One conversation's thread as the session that opened it sees it: the generation is part of the
 * key and pins every call. The key names ids only, never a subject.
 */
export const supportThreadQueryKey = (chatId: string, generation: number) =>
  ["support-chat", chatId, generation] as const;

/**
 * The conversation as the API has it now (`readThread`). Every page says where the conversation
 * stands; the last one read is the newest word on it.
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
      let chat!: SupportChat;
      const thread = await readThread<SupportMessage>(
        () => client.getQueryData<SupportThread>(queryKey),
        async (query) => {
          const page = await apiGet(MESSAGES, query ? { ...pinned, query } : pinned);
          chat = page.chat;
          return page;
        },
      );
      return { ...thread, chat };
    },
    retry: false,
  });
};

/** Closed is for good: no message and no state can follow it, so nothing asks again. */
const isSettled = ({ chat }: SupportThread): boolean => chat.status === "closed";

/** One conversation, kept fresh while it is on screen (`useThread`) until the team closes it. */
export function useSupportThread(chatId: string, { enabled = true } = {}) {
  return useThread((client, generation) => supportThreadQueryOptions(client, chatId, generation), {
    enabled,
    settled: isSettled,
  });
}

const askOlder = (chatId: string, generation: number, cursor: string) =>
  apiGet(MESSAGES, { auth: true, generation, params: { chat_id: chatId }, query: { cursor } });

/** The conversation's older messages, a page at a time (`useOlderPages`). */
export const useOlderSupportMessages = (chatId: string, generation: number): OlderPages =>
  useOlderPages(chatId, generation, supportThreadQueryKey, askOlder);

/** Sends one message for the session it was typed in; the stored one is in the thread at once. */
export async function sendSupportMessage(
  client: QueryClient,
  chatId: string,
  body: string,
  generation: number,
): Promise<SupportMessage> {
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
