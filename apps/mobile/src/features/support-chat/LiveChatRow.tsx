import { router } from "expo-router";
import { useTranslation } from "react-i18next";

import { ACCOUNT_GLYPHS } from "@/components/icons";
import { ListRow } from "@/components/ui";
import { useRefetchOnReturn } from "@/features/quotes/useRequestQuotes";

import { unreadTotal, useRefreshSupportChats, useSupportChats } from "./api";
import { unreadText } from "./format";

/** The conversations screen (`src/app/(app)/support/chats`). */
export const SUPPORT_CHATS_HREF = "/support/chats";

/**
 * The Account menu's Live chat row, a pro's only (#740): it opens the conversations with the
 * team and says under its name how many of the team's messages are unread, across all of them.
 * The count is read when the tab first shows and again each time the pro comes back to it (the
 * tab stays mounted, so nothing else would ask): the first page alone, which carries the total.
 * Nothing in its place while it is unknown, failed, or zero.
 */
export function LiveChatRow() {
  const { t } = useTranslation();
  const { data } = useSupportChats();
  const refresh = useRefreshSupportChats();
  useRefetchOnReturn(refresh);
  const unread = unreadTotal(data) ?? 0;
  return (
    <ListRow
      label={t("supportChat.menu")}
      glyph={ACCOUNT_GLYPHS.liveChat}
      value={unread > 0 ? unreadText(t, unread) : undefined}
      onPress={() => router.push(SUPPORT_CHATS_HREF)}
      testID="account-live-chat"
    />
  );
}
