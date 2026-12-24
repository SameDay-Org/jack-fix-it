import type { Href } from "expo-router";

import { isUuid } from "@/features/quotes/navigation";

/** The conversations screen (`src/app/(app)/support/chats`). */
export const SUPPORT_CHATS_HREF = "/support/chats";

/** One conversation's screen (`src/app/(app)/support/chats/[id]`). */
export const supportChatHref = (id: string): Href => ({
  pathname: "/support/chats/[id]",
  params: { id },
});

/** The conversations with the form that starts one in view, wherever the list was scrolled. */
export const START_CHAT_HREF: Href = { pathname: SUPPORT_CHATS_HREF, params: { start: "1" } };

/** The conversation a link asked the list to open (`?chat=<id>`, see `redirectSystemPath`). */
export const linkedChatHref = (chat: unknown): Href | null =>
  isUuid(chat) ? supportChatHref(chat) : null;
