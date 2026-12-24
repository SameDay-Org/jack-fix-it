import {
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryKey,
  type UseQueryOptions,
} from "@tanstack/react-query";
import { useIsFocused } from "expo-router";
import { useCallback, useRef, useState } from "react";

import { ApiError, isCurrentGeneration, useSession, useSessionGeneration } from "@/api";
import { useInForeground } from "@/features/jobs/api";
import { useRefetchOnReturn } from "@/features/quotes/useRequestQuotes";

import { chatConfig } from "./config";
import {
  addSent,
  appendOlder,
  mergeAfter,
  mergeNewest,
  type Thread,
  type ThreadMessage,
  type ThreadPage,
} from "./thread";

// How any chat's thread is read, kept fresh and changed (#741). Each chat brings its query key and
// its own calls: the job chat's are in `api.ts`.

/** No chat for this caller and id: not a participant, or no such job (404, as for anyone else's). */
export const isChatGone = (error: unknown): boolean =>
  error instanceof ApiError && error.status === 404;

/** Whether the thread at this key ended on that 404: read now, where a render may be behind it. */
export const isThreadGone = (client: QueryClient, queryKey: QueryKey): boolean =>
  isChatGone(client.getQueryState(queryKey)?.error);

/**
 * A thread's read that leaves a gone chat gone. The query keeps its last error only, and the
 * messages it held: a read after the 404 that fails for another reason (offline, a 5xx) would put
 * its error in the 404's place and bring them back. It fails with the 404 again; only an answer
 * from the API opens the chat again. A chat gone on its first answer held nothing to bring back:
 * asked again, it fails with its own error.
 */
export async function readUnlessGone<T>(
  client: QueryClient,
  queryKey: QueryKey,
  generation: number,
  read: () => Promise<T>,
): Promise<T> {
  try {
    return await read();
  } catch (error) {
    const last = client.getQueryState(queryKey)?.error;
    throw isCurrentGeneration(generation) && isChatGone(last) ? last : error;
  }
}

/** The API refused the position the poll asked from (422): an old or malformed cursor. */
const isStaleCursor = (error: unknown): boolean =>
  error instanceof ApiError && error.status === 422;

/**
 * The thread as the API has it now (#73). With a position held (`newestCursor`), only what came
 * after it (`after`), a page at a time while the answer says more is waiting (`more_after`), each
 * folded in with its receipts (`mergeAfter`). Without one (the chat opens, or was empty), or when
 * the API refuses the position (422), the newest page (`mergeNewest`). Each answer is folded into
 * the thread held once it lands: `held` reads it only then, in the same step as the fold, so an
 * older page loaded while the answer was on its way stays.
 */
export async function readThread<M extends ThreadMessage>(
  held: () => Thread<M> | undefined,
  ask: (query?: { after: string }) => Promise<ThreadPage<M>>,
): Promise<Thread<M>> {
  const newest = async () => {
    const page = await ask();
    return mergeNewest(held(), page);
  };
  const start = held();
  if (!start?.newestCursor) return newest();
  const pages: ThreadPage<M>[] = [];
  try {
    let after = start.newestCursor;
    for (;;) {
      const page = await ask({ after });
      pages.push(page);
      // A position that did not move would ask the same again: the next poll goes on.
      if (!page.more_after || !page.newest_cursor || page.newest_cursor === after) break;
      after = page.newest_cursor;
    }
  } catch (error) {
    if (isStaleCursor(error)) return newest();
    throw error;
  }
  return pages.reduce((thread, page) => mergeAfter(thread, page), held() ?? start);
}

/**
 * A chat, kept fresh by a short poll (#73: no live connection; a push reaches the other side
 * when it is away): asked when it opens, then only for what is new (`readThread`) when the
 * screen comes back into focus or the app to the foreground, and every `chatConfig.pollMs`
 * while the screen is focused and the app in the foreground. A blur, the background or a sign-out
 * stops the asking: the signed-out shell unmounts the screen, and a key from a signed-out session
 * is never enabled. A chat that answered 404 is gone for this caller: nothing asks again, and what
 * it held is no longer given (`data`). Nor does anything ask once the thread is `settled`: what it
 * holds can no longer change.
 */
export function useThread<T, K extends QueryKey>(
  optionsFor: (client: QueryClient, generation: number) => UseQueryOptions<T, Error, T, K>,
  {
    enabled = true,
    settled = () => false,
  }: { enabled?: boolean; settled?: (thread: T) => boolean } = {},
) {
  const client = useQueryClient();
  const generation = useSessionGeneration();
  const signedIn = useSession().status === "signedIn";
  const focused = useIsFocused();
  const foreground = useInForeground();
  const live = enabled && signedIn;
  const rests = (thread: T | undefined, error: Error | null) =>
    isChatGone(error) || (thread !== undefined && settled(thread));
  const query = useQuery({
    ...optionsFor(client, generation),
    enabled: live,
    refetchInterval: ({ state }) =>
      live && focused && foreground && !rests(state.data, state.error) ? chatConfig.pollMs : false,
  });
  const { refetch: refetchQuery } = query;
  const asking = live && !rests(query.data, query.error);
  // `refetch` runs even on a disabled query: nothing is asked for a signed-out session.
  const refetch = useCallback(
    () => (asking ? refetchQuery() : Promise.resolve()),
    [asking, refetchQuery],
  );
  useRefetchOnReturn(refetch, asking);
  const data = isChatGone(query.error) ? undefined : query.data;
  return { ...query, data, refetch, generation };
}

/**
 * Changes a held thread with an answer that came beside its reads (a send's, a mark's, an older
 * page's), for the session that asked. Never a thread that is gone: a write would clear the 404 its
 * last read ended on, and bring back the messages, the composer and the polling. `change` returns
 * nothing to leave the thread as it is.
 */
export function changeThread<T>(
  client: QueryClient,
  queryKey: QueryKey,
  generation: number,
  change: (thread: T) => T | undefined,
): void {
  if (!isCurrentGeneration(generation) || isThreadGone(client, queryKey)) return;
  client.setQueryData<T>(queryKey, (thread) => (thread === undefined ? undefined : change(thread)));
}

export type OlderState = "idle" | "loading" | "failed";

/** The way to a thread's older messages: how the last ask went, and asking for the next page. */
export type OlderPages = { state: OlderState; load: () => Promise<void> };

/**
 * The messages before the oldest one held, a page at a time through the thread's cursor. A page
 * lands only in the thread it was asked for: after a sign-out, another sign-in, a chat that is gone
 * (`changeThread`), or a poll that started the thread over (its cursor moved), the answer goes
 * nowhere. `keyOf` and `ask` are the chat's own, the same functions on every render.
 */
export function useOlderPages<M extends ThreadMessage>(
  chatId: string,
  generation: number,
  keyOf: (chatId: string, generation: number) => QueryKey,
  ask: (chatId: string, generation: number, cursor: string) => Promise<ThreadPage<M>>,
): OlderPages {
  const client = useQueryClient();
  const [state, setState] = useState<OlderState>("idle");
  const loading = useRef(false);

  const load = useCallback(async () => {
    const key = keyOf(chatId, generation);
    const cursor = client.getQueryData<Thread<M>>(key)?.olderCursor;
    if (loading.current || !cursor) return;
    loading.current = true;
    setState("loading");
    try {
      const page = await ask(chatId, generation, cursor);
      changeThread<Thread<M>>(client, key, generation, (thread) =>
        thread.olderCursor === cursor ? appendOlder(thread, page) : undefined,
      );
      setState("idle");
    } catch {
      setState("failed");
    } finally {
      loading.current = false;
    }
  }, [ask, chatId, client, generation, keyOf]);

  return { state, load };
}

/**
 * Puts a message the API just stored into its thread at once, for the session it was sent in; a
 * poll in flight is cancelled first, so an answer asked before the message was stored never draws
 * over it.
 */
export async function keepSent<M extends ThreadMessage>(
  client: QueryClient,
  queryKey: QueryKey,
  generation: number,
  message: M,
): Promise<void> {
  // A gone chat being opened again keeps its read: that answer says whether it is back.
  if (!isCurrentGeneration(generation) || isThreadGone(client, queryKey)) return;
  await client.cancelQueries({ queryKey });
  changeThread<Thread<M>>(client, queryKey, generation, (thread) => addSent(thread, message));
}

/** Gives the thread the unread count a mark answered with, for the session that asked. */
export function keepUnread(
  client: QueryClient,
  queryKey: QueryKey,
  generation: number,
  unread: number,
): void {
  changeThread<Thread<ThreadMessage>>(client, queryKey, generation, (thread) => ({
    ...thread,
    unreadCount: unread,
  }));
}
