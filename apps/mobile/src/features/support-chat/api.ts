import {
  infiniteQueryOptions,
  isCancelledError,
  useInfiniteQuery,
  useMutation,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { useCallback, useEffect, useMemo } from "react";

import {
  ApiError,
  apiGet,
  apiPost,
  NetworkError,
  SessionExpiredError,
  useSession,
  useSessionGeneration,
  type GetResponse,
} from "@/api";
import { changeThread } from "@/features/chat/threadApi";

import type { SupportThread } from "./thread";
import { toldByPage } from "./unread";
import { foldWords, tick, type ListPage, type When, type Word } from "./word";

/** A page of the pro's conversations with the team (GET /v1/support/chats, #733). */
export type SupportChatPage = GetResponse<"/v1/support/chats">;
/** One conversation: its subject, where it stands and how much of it is unread. */
export type SupportChat = SupportChatPage["items"][number];
/** `requested` (waiting for the team), `open` (both write) or `closed` (read-only for good). */
export type SupportChatStatus = SupportChat["status"];

/** The cursor of a page: none for the first, the previous page's `next_cursor` after that. */
type Cursor = string | undefined;
type SupportChatPages = InfiniteData<ListPage, unknown>;

/** The API's limit for a subject (`SupportChatIn.subject`). */
export const SUBJECT_MAX = 80;

/**
 * The pro's conversations as the session that asked for them sees them: the generation is part of
 * the key and pins every call. The key names the list and the session, never a subject.
 */
export const supportChatsQueryKey = (generation: number) => ["support-chats", generation] as const;

/**
 * One conversation's thread as the session that opened it sees it: the generation is part of the
 * key and pins every call. The key names ids only, never a subject.
 */
export const supportThreadQueryKey = (chatId: string, generation: number) =>
  ["support-chat", chatId, generation] as const;

/** What the threads this session holds say of their conversations. */
function wordsHeld(client: QueryClient, generation: number): Word[] {
  const threads = client.getQueriesData<SupportThread>({
    queryKey: supportThreadQueryKey("", generation).slice(0, 1),
    predicate: ({ queryKey }) => queryKey[2] === generation,
  });
  return threads.flatMap(([, thread]) =>
    thread ? [{ ...thread.told, chat: { ...thread.chat, unread_count: thread.unreadCount } }] : [],
  );
}

/** The conversation as the list held has it, when the list says that the team closed it. */
export const closedInList = (
  client: QueryClient,
  chatId: string,
  generation: number,
): SupportChat | undefined =>
  flattenChats(client.getQueryData<SupportChatPages>(supportChatsQueryKey(generation))).find(
    (chat) => chat.id === chatId && !isActive(chat),
  );

/**
 * Closes the thread held as soon as any answer says the team closed the conversation, a page of the
 * list included: closed is for good, and no message can be sent from then on, whatever is still to
 * be read. It takes the unread count that came with it, which counts messages the thread may not
 * hold yet: an older count would show the team's last messages as read. The list hears it at once
 * (`keepInList`): the conversation's screen may be gone by now.
 */
export function closeHeld(
  client: QueryClient,
  generation: number,
  chat: SupportChat,
  when: When,
): void {
  const queryKey = supportThreadQueryKey(chat.id, generation);
  const held = client.getQueryData<SupportThread>(queryKey);
  if (!held || !isActive(held.chat)) return;
  changeThread<SupportThread>(client, queryKey, generation, (thread) => ({
    ...thread,
    chat,
    ...toldByPage(thread.told, thread.messages, chat.unread_count, false, when),
  }));
  keepInList(client, generation);
}

export const supportChatsQueryOptions = (generation: number) =>
  infiniteQueryOptions({
    queryKey: supportChatsQueryKey(generation),
    // No `limit`: the page size is the API's own setting.
    queryFn: async ({ client, pageParam, signal }): Promise<ListPage> => {
      const asked = tick();
      const query = { cursor: pageParam };
      const page = await apiGet("/v1/support/chats", { auth: true, signal, generation, query });
      const when = { asked, landed: tick() };
      for (const chat of page.items) if (!isActive(chat)) closeHeld(client, generation, chat, when);
      const landed: ListPage = { ...page, ...when };
      // A next page lands on the ones before it: the list hears the threads once it is there.
      if (pageParam !== undefined) return landed;
      return foldWords([landed], wordsHeld(client, generation))[0] ?? landed;
    },
    initialPageParam: undefined as Cursor,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    retry: false,
  });

/**
 * The signed-in pro's conversations with the team, newest first, a page per `next_cursor`. The
 * Account tab's Live chat row and the conversations screen share it: the screen opens on what the
 * row loaded. Asked for a pro only: anyone else gets a 403, so nothing is asked in their name.
 */
export function useSupportChats() {
  const generation = useSessionGeneration();
  const { status, user } = useSession();
  const list = useInfiniteQuery({
    ...supportChatsQueryOptions(generation),
    enabled: status === "signedIn" && user?.role === "pro",
  });
  useThreadsInList(list.data, generation);
  return list;
}

/**
 * Asks for the first page again and keeps only that page once it is in: one read, never one per
 * page the screen scrolled through. The cache changes in one step when the answer arrives, so no
 * row vanishes while it is on its way. A read of the first page already under way is joined, not
 * cancelled. A next page on its way is dropped first: joined, it would end this read with the old
 * first page and one page more. The end of the list asks for that page again.
 * Rejects with the fetch's error.
 */
async function refreshFirstPage(client: QueryClient, generation: number) {
  const queryKey = supportChatsQueryKey(generation);
  // The list's last fetch was a next page: one still on its way is dropped (cancelling a finished
  // one does nothing).
  if (client.getQueryState(queryKey)?.fetchMeta?.fetchMore)
    await client.cancelQueries({ queryKey });
  return client.infiniteQuery({ ...supportChatsQueryOptions(generation), pages: 1 });
}

export function useRefreshSupportChats(): () => Promise<unknown> {
  const client = useQueryClient();
  const generation = useSessionGeneration();
  return useCallback(() => refreshFirstPage(client, generation), [client, generation]);
}

/** The conversations of every loaded page, in order, each once. */
export function flattenChats(data: SupportChatPages | undefined): SupportChat[] {
  const seen = new Set<string>();
  const chats: SupportChat[] = [];
  for (const chat of data?.pages.flatMap((page) => page.items) ?? []) {
    if (seen.has(chat.id)) continue;
    seen.add(chat.id);
    chats.push(chat);
  }
  return chats;
}

/**
 * The team's unread messages across all the pro's conversations, as the newest answer counts
 * them: the total covers every conversation, whichever page carried it. Undefined until a page
 * is in.
 */
export const unreadTotal = (data: SupportChatPages | undefined): number | undefined =>
  data?.pages.at(-1)?.unread_total;

/**
 * The conversations as the cache holds them, without asking: for a conversation's own screen,
 * which reads its subject and whether another one is going while the list is there.
 */
export function useHeldSupportChats(): SupportChat[] {
  const generation = useSessionGeneration();
  const { data } = useInfiniteQuery({ ...supportChatsQueryOptions(generation), enabled: false });
  useThreadsInList(data, generation);
  return useMemo(() => flattenChats(data), [data]);
}

/**
 * Puts what the threads know in the list (`foldWords`): where each conversation stands, what is
 * unread in it, and the badge's total. To be called whenever a thread or the list changed, in any
 * order; it writes nothing when the list has it already.
 */
export function keepInList(client: QueryClient, generation: number): void {
  const queryKey = supportChatsQueryKey(generation);
  const state = client.getQueryState<SupportChatPages>(queryKey);
  if (!state?.data) return;
  const pages = foldWords(state.data.pages, wordsHeld(client, generation));
  if (pages === state.data.pages) return;
  client.setQueryData(queryKey, { ...state.data, pages }, { updatedAt: state.dataUpdatedAt });
}

/**
 * The list hears the threads again when it changes: a next page lands on the pages as they were
 * when it was asked.
 */
function useThreadsInList(data: SupportChatPages | undefined, generation: number): void {
  const client = useQueryClient();
  useEffect(() => {
    if (data) keepInList(client, generation);
  }, [client, data, generation]);
}

/** Waiting for the team or open: the one conversation the pro has going, if any. */
export const isActive = (chat: SupportChat): boolean => chat.status !== "closed";

/** A conversation to start, for the session the button was pressed in. */
export type StartChatVariables = { subject: string; generation: number };

/** The conversation that is going once a start has settled. */
export type StartedChat = {
  chat: SupportChat;
  /**
   * The API created it for this request (a 201). False: it was found going after the request got
   * no answer or a 409, and may be one started elsewhere.
   */
  created: boolean;
};

/** The first page with `chat` on top, unless a newer answer lists it already, as it is by now. */
function withStarted(data: SupportChatPages | undefined, chat: SupportChat) {
  if (data === undefined || flattenChats(data).some(({ id }) => id === chat.id)) return undefined;
  const pages = data.pages.map((page, index) =>
    index === 0 ? { ...page, items: [chat, ...page.items] } : page,
  );
  return { ...data, pages };
}

/**
 * The conversation may be going although this request did not say so: it got no answer (the API
 * can take longer to answer a start than the app waits, and it writes the conversation first),
 * or the pro already has one (409: another phone, or an earlier try that did get through).
 */
const mayBeGoing = (error: unknown): boolean =>
  error instanceof NetworkError || (error instanceof ApiError && error.status === 409);

/**
 * The first page read anew. A read already under way is dropped first: it may have left before
 * the conversation was written, and its answer would hide it.
 */
async function readFirstPageAgain(client: QueryClient, generation: number) {
  await client.cancelQueries({ queryKey: supportChatsQueryKey(generation) });
  return refreshFirstPage(client, generation);
}

/**
 * Starts a conversation named by its subject (POST /v1/support/chats); it then waits for the team
 * (`requested`), and the cached list takes it on top at once.
 *
 * A start is never offered twice for one conversation. When the request may have gone through
 * (`mayBeGoing`), the list is read again before anything is said: a conversation found going is
 * the result, as if the start had answered. Only with none going (or with the list out of reach)
 * does the start fail, with the request's own error, or a plain one when the list did answer.
 */
export function useStartChat() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ subject, generation }: StartChatVariables): Promise<StartedChat> => {
      try {
        const chat = await apiPost("/v1/support/chats", { subject }, { auth: true, generation });
        return { chat, created: true };
      } catch (error) {
        if (!mayBeGoing(error)) throw error;
        let going: SupportChat | undefined;
        try {
          going = (await readFirstPageAgain(client, generation)).pages[0]?.items.find(isActive);
        } catch (listError) {
          // Dropped with its session: nothing more to say, and not the request's old error.
          if (endedWithSession(listError)) throw listError;
          // The list is out of reach too: the request's own error says why.
          throw error;
        }
        if (going) return { chat: going, created: false };
        // The list answered and nothing is going: the connection works, the start did not.
        throw new Error("The conversation did not start");
      }
    },
    onSuccess: async ({ chat, created }, { generation }) => {
      // One found going came with the list just read.
      if (!created) return;
      const queryKey = supportChatsQueryKey(generation);
      // A read under way may have left before the conversation was written, and would hide it.
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, (data: SupportChatPages | undefined) =>
        withStarted(data, chat),
      );
    },
  });
}

/**
 * The read or the start ended with its session (signed out, or another account took over, and the
 * cache went with it). Nothing failed for whoever is on screen now: it is not said.
 */
export const endedWithSession = (error: unknown): boolean =>
  error instanceof SessionExpiredError || isCancelledError(error);

/**
 * Why the conversations did not load:
 * - `offline`: no answer (no connection, or a timeout);
 * - `busy`: asked too often in a row (429);
 * - `generic`: anything else. The API's own message is never shown.
 */
export type ChatsFailure = "offline" | "busy" | "generic";

export function chatsFailure(error: unknown): ChatsFailure {
  if (error instanceof NetworkError) return "offline";
  if (error instanceof ApiError && error.status === 429) return "busy";
  return "generic";
}

/**
 * Why a conversation did not start:
 * - `invalid`: the API refused the subject (422);
 * - `busy`: too many starts in a row (429);
 * - `offline`: no answer, from the start or from the list read after it;
 * - `generic`: anything else, a start that the list then showed had not gone through included.
 */
export type StartFailure = "invalid" | ChatsFailure;

export function startFailure(error: unknown): StartFailure {
  if (error instanceof ApiError && error.status === 422) return "invalid";
  return chatsFailure(error);
}
