import type { apiGet, GetResponse } from "@/api";

import type { SupportChat, SupportChatPage } from "../api";
import type { SupportMessage } from "../thread";
import {
  navigation,
  NOW,
  routerMock as baseRouterMock,
} from "../../opportunities/__tests__/helpers";

// One object for the screen's life, as the real one is.
const screenNavigation = {
  setParams: (params: Record<string, unknown>) => {
    navigation.setParams(params as Record<string, string>);
  },
  isFocused: jest.fn(() => true),
};
/** Whether the list is still the screen on top (`navigation.isFocused`). */
export const isFocused = screenNavigation.isFocused;
export const routerMock = { ...baseRouterMock, useNavigation: () => screenNavigation };

export {
  freezeClock,
  navigation,
  newQueryClient,
  NOW,
  renderWithQuery,
} from "../../opportunities/__tests__/helpers";
export { apiMock } from "../../pro-jobs/__tests__/helpers";
export { signedIn } from "../../home/__tests__/helpers";
export { METRICS } from "../../auth/__tests__/helpers";

export const CHATS = "/v1/support/chats";

export const chatId = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

/** A closed conversation started `n` days before the frozen clock (2026-10-28), nothing unread. */
export const chat = (n: number, overrides: Partial<SupportChat> = {}): SupportChat => {
  const day = String(28 - n).padStart(2, "0");
  return {
    id: chatId(n),
    subject: `Question ${n}`,
    status: "closed",
    created_at: `2026-10-${day}T09:00:00Z`,
    accepted_at: `2026-10-${day}T09:05:00Z`,
    closed_at: `2026-10-${day}T10:00:00Z`,
    last_message_at: `2026-10-${day}T09:50:00Z`,
    unread_count: 0,
    ...overrides,
  };
};

/** Started today and not accepted yet: nobody has written. */
export const WAITING = chat(0, {
  subject: "Payout question",
  status: "requested",
  accepted_at: null,
  closed_at: null,
  last_message_at: null,
});

/** Accepted, with two of the team's messages unread. */
export const OPEN = chat(0, {
  subject: "Payout question",
  status: "open",
  closed_at: null,
  unread_count: 2,
});

/** A page whose unread total is its rows' own unless a test says otherwise. */
export const chatsPage = (
  items: SupportChat[],
  next_cursor: string | null = null,
  unread_total = items.reduce((sum, item) => sum + item.unread_count, 0),
): SupportChatPage => ({ items, next_cursor, unread_total });

type Sent = { query?: { cursor?: string } };
/** The answer for a cursor (none for the first page): a page, or an error to reject with. */
export type Answers = Map<string | undefined, SupportChatPage | Error>;

/** Answers the conversations by cursor; any other path is an error a test would see. */
export function routeChats(mock: jest.MockedFunction<typeof apiGet>, answers: Answers) {
  const route = (path: string, options?: Sent) => {
    if (path !== CHATS) return Promise.reject(new Error(`unexpected GET ${path}`));
    const answer = answers.get(options?.query?.cursor);
    return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
  };
  mock.mockImplementation(route as unknown as typeof apiGet);
}

/** The cursor of each GET of the conversations, in order (undefined for the first page). */
export const chatCursors = (mock: jest.MockedFunction<typeof apiGet>) =>
  mock.mock.calls
    .filter(([path]) => (path as string) === CHATS)
    .map(([, options]) => (options as Sent | undefined)?.query?.cursor);

export type ThreadAnswer = GetResponse<"/v1/support/chats/{chat_id}/messages">;

/** A message of the team, `n` minutes before the frozen clock, unless a test says otherwise. */
export const supportMessage = (
  n: number,
  overrides: Partial<SupportMessage> = {},
): SupportMessage => ({
  id: `7c000000-0000-4000-8000-${String(n).padStart(12, "0")}`,
  sender: "team",
  body: `Message ${n}`,
  created_at: new Date(NOW - n * 60_000).toISOString(),
  ...overrides,
});

/** A page of a conversation; its unread count is the conversation's own unless a test says so. */
export const threadPage = (
  of: SupportChat,
  items: SupportMessage[] = [],
  overrides: Partial<ThreadAnswer> = {},
): ThreadAnswer => ({
  chat: of,
  items,
  next_cursor: null,
  newest_cursor: items[0] ? `at-${items[0].id}` : null,
  more_after: false,
  unread_count: of.unread_count,
  ...overrides,
});
