import {
  infiniteQueryOptions,
  isCancelledError,
  useInfiniteQuery,
  useMutation,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { useCallback, useMemo } from "react";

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

/** A page of the pro's conversations with the team (GET /v1/support/chats, #733). */
export type SupportChatPage = GetResponse<"/v1/support/chats">;
/** One conversation: its subject, where it stands and how much of it is unread. */
export type SupportChat = SupportChatPage["items"][number];
/** `requested` (waiting for the team), `open` (both write) or `closed` (read-only for good). */
export type SupportChatStatus = SupportChat["status"];

/** The cursor of a page: none for the first, the previous page's `next_cursor` after that. */
type Cursor = string | undefined;
type SupportChatPages = InfiniteData<SupportChatPage, unknown>;

/** The API's limit for a subject (`SupportChatIn.subject`). */
export const SUBJECT_MAX = 80;

/**
 * The pro's conversations as the session that asked for them sees them: the generation is part of
 * the key and pins every call. The key names the list and the session, never a subject.
 */
export const supportChatsQueryKey = (generation: number) => ["support-chats", generation] as const;

export const supportChatsQueryOptions = (generation: number) =>
  infiniteQueryOptions({
    queryKey: supportChatsQueryKey(generation),
    // No `limit`: the page size is the API's own setting.
    queryFn: ({ pageParam, signal }): Promise<SupportChatPage> =>
      apiGet("/v1/support/chats", { auth: true, signal, generation, query: { cursor: pageParam } }),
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
  return useInfiniteQuery({
    ...supportChatsQueryOptions(generation),
    enabled: status === "signedIn" && user?.role === "pro",
  });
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
  const { data } = useInfiniteQuery({
    ...supportChatsQueryOptions(useSessionGeneration()),
    enabled: false,
  });
  return useMemo(() => flattenChats(data), [data]);
}

/**
 * Puts a conversation as its thread has it (`at`: when that answer came) in the list, and moves
 * the unread total by what was read in it. The list's own answer stays when it is newer, or when
 * it does not hold the conversation.
 */
export function keepInList(client: QueryClient, generation: number, chat: SupportChat, at: number) {
  const queryKey = supportChatsQueryKey(generation);
  const state = client.getQueryState<SupportChatPages>(queryKey);
  const listed = flattenChats(state?.data).find(({ id }) => id === chat.id);
  if (!state?.data || !listed || state.dataUpdatedAt > at) return;
  if (listed.status === chat.status && listed.unread_count === chat.unread_count) return;
  const read = listed.unread_count - chat.unread_count;
  const pages = state.data.pages.map((page) => ({
    ...page,
    items: page.items.map((item) => (item.id === chat.id ? chat : item)),
    unread_total: Math.max(0, page.unread_total - read),
  }));
  client.setQueryData(queryKey, { ...state.data, pages }, { updatedAt: at });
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

/** The first page with `chat` on top. One a page lists already still shows once (`flattenChats`). */
function withStarted(data: SupportChatPages | undefined, chat: SupportChat) {
  if (data === undefined) return undefined;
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
    onSuccess: ({ chat, created }, { generation }) => {
      // One found going came with the list just read.
      if (!created) return;
      client.setQueryData(supportChatsQueryKey(generation), (data: SupportChatPages | undefined) =>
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
