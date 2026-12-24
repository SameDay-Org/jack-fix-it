import { useQueryClient } from "@tanstack/react-query";
import { router, useIsFocused, useLocalSearchParams } from "expo-router";
import { useCallback, useEffect, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Text, View } from "react-native";

import { announce, Avatar, Button, Screen, showToast } from "@/components/ui";
import {
  ChatBar,
  ChatBarPlaceholder,
  ChatKeyboardView,
  ChatSkeleton,
  ChatState,
} from "@/features/chat/ChatScreen";
import { Composer, useBarBottom } from "@/features/chat/Composer";
import { threadRows } from "@/features/chat/thread";
import { isChatGone, isThreadGone } from "@/features/chat/threadApi";
import { LIST_EDGE, ThreadList, useThreadScroll } from "@/features/chat/ThreadList";
import { useNewestVisible } from "@/features/chat/useNewestVisible";
import { useReadMarker } from "@/features/chat/useReadMarker";
import { useSendQueue, type SendOutcome } from "@/features/chat/useSendQueue";
import { isUuid } from "@/features/quotes/navigation";
import { useSettledError } from "@/features/quotes/useRequestQuotes";

import { isActive, useHeldSupportChats, type SupportChatStatus } from "./api";
import { START_CHAT_HREF, SUPPORT_CHATS_HREF } from "./links";
import {
  isNotOpen,
  isThreadClosed,
  markSupportRead,
  sendSupportMessage,
  supportThreadQueryKey,
  useKeepInList,
  useOlderSupportMessages,
  useSupportThread,
} from "./thread";
import { WaitingRoom } from "./WaitingRoom";

const ignoreUnread = () => undefined; // The list takes the count from the thread (`useKeepInList`).

/**
 * One conversation with the team (`/support/chats/[id]`, #741), a pro's only, in the job chat's
 * shape: its subject on the navy bar, then where it stands.
 *
 * - Waiting for the team: a full-screen wait with no composer. The first message of the team turns
 *   it into the conversation, with nothing to tap.
 * - Open: the bubbles, the older ones as they scroll up, and the composer. New messages come by a
 *   poll while the screen is up (`useSupportThread`), and are marked read once on screen.
 * - Closed: read-only for good, with a way to start another while none is going.
 *
 * A message the API refuses because the conversation is not open any more (409) stays as "Not
 * sent", and the thread is asked for again: the screen then shows where it stands.
 */
export function SupportChatScreen() {
  const { t } = useTranslation();
  const { id } = useLocalSearchParams<{ id: string }>();
  const client = useQueryClient();
  const valid = isUuid(id);
  const {
    data: thread,
    error,
    refetch,
    isFetching,
    dataUpdatedAt,
    generation,
  } = useSupportThread(id, { enabled: valid });
  const shownError = useSettledError(thread, error);
  const gone = !valid || isChatGone(shownError);
  const older = useOlderSupportMessages(id, generation);
  const { listRef, toNewest, ...scroll } = useThreadScroll();
  useKeepInList(thread, generation);
  useStatusAnnouncement(gone ? undefined : thread?.chat.status);
  const held = useHeldSupportChats();

  const onDone = useCallback(
    (outcome: Exclude<SendOutcome, "void">) => {
      // The toast says itself. A closed conversation is announced when the thread shows it.
      if (outcome === "tooFast") showToast({ message: t("chat.tooFast"), tone: "danger" });
      else announce(outcome === "sent" ? t("chat.announce.sent") : t("chat.announce.failed"));
    },
    [t],
  );
  const queue = useSendQueue(id, generation, {
    // Asked again unless the thread already knows why: gone, or closed.
    onClosed: () => {
      if (isThreadGone(client, supportThreadQueryKey(id, generation))) return;
      if (!isThreadClosed(client, id, generation)) void refetch();
    },
    onDone,
    deliver: sendSupportMessage,
    isClosed: isNotOpen,
  });
  const messages = thread?.messages;
  const rows = useMemo(
    () => (messages ? threadRows(messages, queue.pending) : []),
    [messages, queue.pending],
  );
  const visible = useNewestVisible(generation, rows, LIST_EDGE);
  useReadMarker(id, generation, thread, visible.newest, ignoreUnread, markSupportRead);

  const send = (text: string) => {
    queue.send(text);
    toNewest();
  };

  const subject = gone ? undefined : (thread?.chat ?? held.find((chat) => chat.id === id))?.subject;
  const status = thread?.chat.status;
  const otherGoing = held.some((chat) => isActive(chat) && chat.id !== id);

  let body;
  if (gone) {
    body = (
      <ChatState
        title={t("chat.notFound.title")}
        body={t("chat.notFound.body")}
        action={t("supportChat.thread.toList")}
        onAction={() => router.dismissTo(SUPPORT_CHATS_HREF)}
        testID="support-chat-gone"
      />
    );
  } else if (thread && status === "requested") {
    body = <WaitingRoom offline={error !== null} />;
  } else if (thread) {
    body = (
      <ThreadList
        rows={rows}
        listRef={listRef}
        scroll={scroll}
        visible={visible}
        older={older}
        more={thread.olderCursor !== null}
        start={t("supportChat.thread.start")}
        peerName={t("supportChat.thread.team.lead")}
        now={dataUpdatedAt}
        closed={status === "closed"}
        onRetry={queue.retry}
        receipts={false}
      />
    );
  } else if (shownError) {
    body = (
      <ChatState
        title={t("chat.error.title")}
        body={t("chat.error.body")}
        action={t("chat.error.retry")}
        onAction={() => void refetch()}
        busy={isFetching}
        testID="support-chat-error"
      />
    );
  } else {
    body = <ChatSkeleton />;
  }

  return (
    <Screen bar="hero" edges={[]} testID="support-chat-screen">
      {/* Light under the bar too, so its rounded bottom corners round onto the conversation. */}
      <View className="flex-1 bg-gray-50">
        <ChatBar fallback={SUPPORT_CHATS_HREF}>
          {subject !== undefined || gone || shownError ? (
            <TeamTitle subject={subject} />
          ) : (
            <ChatBarPlaceholder />
          )}
        </ChatBar>
        <ChatKeyboardView>
          <View className="flex-1">{body}</View>
          {gone ? null : status === "open" ? (
            <Composer
              name={t("supportChat.thread.team.inline")}
              sending={queue.pending.some((item) => item.state === "sending")}
              notice={null}
              onSend={send}
            />
          ) : status === "closed" ? (
            <ClosedConversation canStart={!otherGoing} />
          ) : null}
        </ChatKeyboardView>
      </View>
    </Screen>
  );
}

/**
 * Says out loud that the team joined or closed the conversation while the pro had it open. Only
 * the screen in front says it: the same conversation may be open under it too, from a push (#893).
 */
function useStatusAnnouncement(status: SupportChatStatus | undefined): void {
  const { t } = useTranslation();
  const focused = useIsFocused();
  const last = useRef(status);
  useEffect(() => {
    const before = last.current;
    last.current = status;
    if (!focused || before === undefined || before === status) return;
    if (status === "open") announce(t("supportChat.thread.joined"));
    if (status === "closed") announce(t("supportChat.thread.closed.title"));
  }, [focused, status, t]);
}

/** Who the pro talks with and what about; the screen's name alone when no subject is known. */
function TeamTitle({ subject }: { subject: string | undefined }) {
  const { t } = useTranslation();
  return (
    <>
      {/* Decorative: the words beside it say who. */}
      <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
        <Avatar name={t("brand.name")} size="md" />
      </View>
      <View className="flex-1">
        <Text
          accessibilityRole="header"
          numberOfLines={2}
          className="text-headline text-white"
          testID="support-chat-subject-title"
        >
          {subject ?? t("supportChat.title")}
        </Text>
        <Text numberOfLines={1} className="text-footnote text-white">
          {t("supportChat.thread.team.name")}
        </Text>
      </View>
    </>
  );
}

/**
 * In place of the composer once the team closed the conversation: that, and the way to another.
 * Not while one is going (`canStart` false): there is one at a time, and nothing to start.
 */
function ClosedConversation({ canStart }: { canStart: boolean }) {
  const { t } = useTranslation();
  const paddingBottom = useBarBottom();
  return (
    <View
      className="gap-4 bg-white px-6 pt-4"
      style={{ paddingBottom: paddingBottom + CLOSED_BOTTOM }}
      testID="support-chat-closed"
    >
      <View accessible className="gap-1">
        <Text accessibilityRole="header" className="text-center text-headline text-navy-900">
          {t("supportChat.thread.closed.title")}
        </Text>
        <Text className="text-center text-callout text-gray-500">{t("chat.closed.body")}</Text>
      </View>
      {canStart ? (
        <Button
          label={t("supportChat.thread.closed.start")}
          onPress={() => router.dismissTo(START_CHAT_HREF)}
          testID="support-chat-start-new"
        />
      ) : null}
    </View>
  );
}

// Under the closed bar's last line, on top of the bar's own breathing room.
const CLOSED_BOTTOM = 8;
