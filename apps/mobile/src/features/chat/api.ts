import { queryOptions, type QueryClient } from "@tanstack/react-query";

import { apiGet, apiPost } from "@/api";

import type { ChatMessage, Thread } from "./thread";
import {
  keepSent,
  keepUnread,
  readThread,
  readUnlessGone,
  useOlderPages,
  useThread,
  type OlderPages,
} from "./threadApi";

export { isChatGone, type OlderState } from "./threadApi";

type ChatHref = {
  pathname: "/jobs/[id]/chat";
  params: { id: string; request?: string };
};

/**
 * The chat of one job. A customer passes the request the job belongs to: the chat reads the pro's
 * name and whether the chat is closed from the job view the customer already holds.
 */
export const chatHref = (jobId: string, requestId?: string): ChatHref => ({
  pathname: "/jobs/[id]/chat",
  params: requestId === undefined ? { id: jobId } : { id: jobId, request: requestId },
});

/**
 * One job's thread as the session that opened it sees it: the generation is part of the key and
 * pins every call, so an answer for a session that is gone never lands where the next one reads.
 */
export const chatQueryKey = (jobId: string, generation: number) =>
  ["chat", jobId, generation] as const;

const MESSAGES = "/v1/jobs/{job_id}/messages";

/** The job's thread as the API has it now (`readThread`). The page size is the API's own default. */
export const chatQueryOptions = (client: QueryClient, jobId: string, generation: number) => {
  const queryKey = chatQueryKey(jobId, generation);
  return queryOptions({
    queryKey,
    queryFn: ({ signal }): Promise<Thread> => {
      const pinned = { auth: true, signal, generation, params: { job_id: jobId } } as const;
      return readUnlessGone(client, queryKey, generation, () =>
        readThread(
          () => client.getQueryData<Thread>(queryKey),
          (query) => apiGet(MESSAGES, query ? { ...pinned, query } : pinned),
        ),
      );
    },
    retry: false,
  });
};

/** The job's chat, kept fresh while it is on screen (`useThread`). */
export function useChat(jobId: string, { enabled = true } = {}) {
  return useThread((client, generation) => chatQueryOptions(client, jobId, generation), {
    enabled,
  });
}

const askOlder = (jobId: string, generation: number, cursor: string) =>
  apiGet(MESSAGES, { auth: true, generation, params: { job_id: jobId }, query: { cursor } });

/** The job's older messages, a page at a time (`useOlderPages`). */
export const useOlderMessages = (jobId: string, generation: number): OlderPages =>
  useOlderPages(jobId, generation, chatQueryKey, askOlder);

/**
 * Sends one message for the session it was typed in. The stored message (masked where it showed
 * contact details) goes into the thread at once (`keepSent`).
 */
export async function sendMessage(
  client: QueryClient,
  jobId: string,
  body: string,
  generation: number,
): Promise<ChatMessage> {
  const message = await apiPost(
    MESSAGES,
    { body },
    { auth: true, generation, params: { job_id: jobId } },
  );
  await keepSent<ChatMessage>(client, chatQueryKey(jobId, generation), generation, message);
  return message;
}

/**
 * Moves the caller's read marker up to `upTo` (the API only moves it forward) and returns the
 * unread count the API answers with; the thread takes it at once, for the session that asked.
 */
export async function markRead(
  client: QueryClient,
  jobId: string,
  upTo: string,
  generation: number,
): Promise<number> {
  const { unread_count: unread } = await apiPost(
    "/v1/jobs/{job_id}/messages/read",
    { up_to: upTo },
    { auth: true, generation, params: { job_id: jobId } },
  );
  keepUnread(client, chatQueryKey(jobId, generation), generation, unread);
  return unread;
}
