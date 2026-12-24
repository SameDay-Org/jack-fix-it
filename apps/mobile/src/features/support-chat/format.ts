import type { TFunction } from "i18next";

import type { StatusTone } from "@/components/ui";
import { sentDay } from "@/features/history/format";

import type { SupportChat, SupportChatStatus } from "./api";

/** Each status's chip: its words carry the status (docs/glossary.md), the tone only repeats it. */
export const STATUS_TONE: Record<SupportChatStatus, StatusTone> = {
  requested: "info",
  open: "success",
  closed: "neutral",
};

/** Past this a count reads "99+". */
const COUNT_MAX = 99;

/** The count as a badge shows it. */
export const countText = (count: number): string =>
  count > COUNT_MAX ? `${COUNT_MAX}+` : String(count);

/** "2 unread messages": what a count or a dot means, in words. */
export const unreadText = (t: TFunction, count: number): string =>
  t("supportChat.unread", { count });

/** The day the conversation started: "Today", "Yesterday", then the date. */
export const startedDay = (t: TFunction, chat: SupportChat, now: number): string =>
  sentDay(t, chat.created_at, now);

/** The conversation read as one: "Payout question, Open, Today, 2 unread messages". */
export function chatLabel(t: TFunction, chat: SupportChat, now: number): string {
  const parts = [chat.subject, t(`supportChat.status.${chat.status}`), startedDay(t, chat, now)];
  if (chat.unread_count > 0) parts.push(unreadText(t, chat.unread_count));
  return parts.join(", ");
}
