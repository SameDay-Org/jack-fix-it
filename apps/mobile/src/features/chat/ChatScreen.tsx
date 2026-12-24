import { router, useLocalSearchParams, type Href } from "expo-router";
import type { TFunction } from "i18next";
import { useCallback, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AccessibilityInfo, KeyboardAvoidingView, ScrollView, Text, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { Avatar, Button, Screen, Skeleton } from "@/components/ui";
import { backToPrevious } from "@/features/auth/components/BackButton";
import { isUuid } from "@/features/quotes/navigation";
import { useSettledError } from "@/features/quotes/useRequestQuotes";

import { isChatGone, useChat, useOlderMessages } from "./api";
import { ClosedBar, Composer } from "./Composer";
import { useChatPeer, type ChatPeer } from "./peer";
import { threadRows } from "./thread";
import { LIST_EDGE, ThreadList, useThreadScroll } from "./ThreadList";
import { useNewestVisible } from "./useNewestVisible";
import { useReadMarker } from "./useReadMarker";
import { useSendQueue, type SendOutcome } from "./useSendQueue";

/**
 * The chat of one job (`/jobs/[id]/chat`, #74), the same screen for both sides: a navy top bar with
 * the way back, the other side's initials and first name; the conversation in bubbles (mine on the
 * right in navy, theirs on the left in white), newest at the bottom, with day headings and the time
 * under each run; older messages through the cursor; and the composer, or, once the job is closed,
 * a calm word that the chat is read-only. The chat asks for new messages while it is open
 * (`useChat`) and marks them read up to the newest one on screen (`useNewestVisible`,
 * `useReadMarker`). A customer's link carries the request too (`request`), from which the pro's
 * name and the job's state are read.
 */
export function ChatScreen() {
  const { t } = useTranslation();
  const { id, request } = useLocalSearchParams<{ id: string; request?: string }>();
  const valid = isUuid(id);
  const peer = useChatPeer(id, request);
  const {
    data: thread,
    error,
    refetch,
    isFetching,
    dataUpdatedAt,
    generation,
  } = useChat(id, { enabled: valid });
  const shownError = useSettledError(thread, error);
  const older = useOlderMessages(id, generation);
  const [closedBySend, setClosedBySend] = useState(false);
  const closed = peer.closed || closedBySend;
  const { listRef, toNewest, ...scroll } = useThreadScroll();

  const onDone = useCallback(
    (outcome: Exclude<SendOutcome, "void">) => {
      // What happened, and why when the reason changes what to do next.
      AccessibilityInfo.announceForAccessibility(
        outcome === "sent"
          ? t("chat.announce.sent")
          : outcome === "closed"
            ? t("chat.closed.title")
            : outcome === "tooFast"
              ? t("chat.tooFast")
              : t("chat.announce.failed"),
      );
    },
    [t],
  );
  const queue = useSendQueue(id, generation, {
    onClosed: () => setClosedBySend(true),
    onDone,
  });
  const rows = useMemo(
    () => (thread ? threadRows(thread.messages, queue.pending) : []),
    [queue.pending, thread],
  );
  const visible = useNewestVisible(generation, rows, LIST_EDGE);
  useReadMarker(id, generation, thread, visible.newest, peer.onUnread);

  const names = peerNames(t, peer);
  const sending = queue.pending.some((item) => item.state === "sending");

  const send = (text: string) => {
    queue.send(text);
    toNewest();
  };

  let body;
  if (!valid || isChatGone(shownError)) {
    body = (
      <ChatState
        title={t("chat.notFound.title")}
        body={t("chat.notFound.body")}
        action={t("chat.notFound.home")}
        onAction={() => router.dismissTo("/")}
        testID="chat-not-found"
      />
    );
  } else if (thread) {
    body =
      rows.length === 0 ? (
        <EmptyChat name={peer.fullName} inline={names.inline} closed={closed} />
      ) : (
        <ThreadList
          rows={rows}
          listRef={listRef}
          scroll={scroll}
          visible={visible}
          older={older}
          more={thread.olderCursor !== null}
          start={t("chat.start")}
          peerName={names.lead}
          now={dataUpdatedAt}
          closed={closed}
          onRetry={queue.retry}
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
        testID="chat-error"
      />
    );
  } else {
    body = <ChatSkeleton />;
  }

  return (
    <Screen bar="hero" edges={[]} testID="chat-screen">
      {/* Light under the bar too, so its rounded bottom corners round onto the conversation. */}
      <View className="flex-1 bg-gray-50">
        <ChatTopBar peer={peer} name={names.lead} role={names.role} />
        <ChatKeyboardView>
          <View className="flex-1">{body}</View>
          {thread && valid ? (
            closed ? (
              <ClosedBar />
            ) : (
              <Composer name={names.inline} sending={sending} notice={queue.notice} onSend={send} />
            )
          ) : null}
        </ChatKeyboardView>
      </View>
    </Screen>
  );
}

/**
 * Lifts the list and the composer over the keyboard. Padding on both platforms (the app draws edge
 * to edge on Android); the offset adds back the status bar `Screen` starts the content below.
 */
export function ChatKeyboardView({ children }: { children: ReactNode }) {
  const { top } = useSafeAreaInsets();
  return (
    <KeyboardAvoidingView
      behavior="padding"
      keyboardVerticalOffset={top}
      className="flex-1"
      testID="chat-keyboard"
    >
      {children}
    </KeyboardAvoidingView>
  );
}

type PeerNames = { lead: string; inline: string; role: string };

/**
 * The other side as a sentence starts with them, inside one, and what they are on this job. A
 * deleted account (#592) is "Deleted user" in both places.
 */
function peerNames(t: TFunction, peer: ChatPeer): PeerNames {
  const name = peer.deleted ? t("common.deletedUser") : peer.firstName;
  if (peer.role === "pro") {
    return {
      lead: name ?? t("chat.peer.pro.fallback"),
      inline: name ?? t("chat.peer.pro.inline"),
      role: t("chat.peer.pro.role"),
    };
  }
  return {
    lead: name ?? t("chat.peer.customer.fallback"),
    inline: name ?? t("chat.peer.customer.inline"),
    role: t("chat.peer.customer.role"),
  };
}

const AVATAR_SIZE = 48;
const NAME_WIDTH = "45%";

/** Who the chat is with, in the bar (a placeholder until the job answers). */
function ChatTopBar({ peer, name, role }: { peer: ChatPeer; name: string; role: string }) {
  return (
    <ChatBar fallback="/">
      {peer.known ? (
        <>
          {/* Decorative: the name beside it says who; with no name, a plain circle. */}
          <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
            <Avatar name={peer.fullName ?? ""} size="md" />
          </View>
          <View className="flex-1">
            <Text
              accessibilityRole="header"
              numberOfLines={1}
              className="text-headline text-white"
              testID="chat-peer-name"
            >
              {name}
            </Text>
            <Text numberOfLines={2} className="text-footnote text-white">
              {role}
            </Text>
          </View>
        </>
      ) : (
        <ChatBarPlaceholder />
      )}
    </ChatBar>
  );
}

/** A chat's navy bar: the way back (to `fallback` with no screen behind), then what it is about. */
export function ChatBar({ fallback, children }: { fallback: Href; children: ReactNode }) {
  const { t } = useTranslation();
  return (
    <View
      className="z-10 flex-row items-center gap-3 rounded-b-xl bg-navy-900 px-4 pb-4 pt-2"
      testID="chat-top-bar"
    >
      <Button
        glyph="back"
        variant="hero"
        label={t("common.back")}
        onPress={() => backToPrevious(fallback)}
        testID="chat-back"
      />
      {children}
    </View>
  );
}

/** The bar's picture and name while they are not known. */
export function ChatBarPlaceholder() {
  return (
    <View
      className="flex-1 flex-row items-center gap-3"
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      testID="chat-peer-loading"
    >
      <View
        className="rounded-pill bg-white/15"
        style={{ width: AVATAR_SIZE, height: AVATAR_SIZE }}
      />
      <View className="h-4 rounded-pill bg-white/15" style={{ width: NAME_WIDTH }} />
    </View>
  );
}

type EmptyChatProps = {
  /** The other side's name for the initials; none for a plain circle. */
  name: string | null;
  /** Inside a sentence ("Dan", "your pro"). */
  inline: string;
  /** A read-only chat with nothing in it: no hello to offer. */
  closed: boolean;
};

/** No message yet: who to say hello to and what the chat is for, or that nothing was sent. */
function EmptyChat({ name, inline, closed }: EmptyChatProps) {
  const { t } = useTranslation();
  return (
    // Scrolls when the keyboard leaves it less room than it needs, rather than clipping its top.
    <ScrollView
      className="flex-1"
      contentContainerClassName="flex-grow items-center justify-center gap-3 px-8 py-6"
      keyboardShouldPersistTaps="handled"
      testID="chat-empty"
    >
      <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
        <Avatar name={name ?? ""} size="lg" />
      </View>
      <Text accessibilityRole="header" className="text-center text-title-2 text-navy-900">
        {closed ? t("chat.empty.closedTitle") : t("chat.empty.title", { name: inline })}
      </Text>
      <Text className="text-center text-callout text-gray-500">
        {closed ? t("chat.empty.closedBody") : t("chat.empty.body")}
      </Text>
    </ScrollView>
  );
}

type ChatStateProps = {
  title: string;
  body: string;
  action: string;
  onAction: () => void;
  busy?: boolean;
  testID: string;
};

/** A state of the whole conversation area: what happened, then what to do next. */
export function ChatState({ title, body, action, onAction, busy, testID }: ChatStateProps) {
  return (
    <View className="flex-1 justify-center gap-6 px-8" testID={testID}>
      <View className="gap-2">
        <Text accessibilityRole="header" className="text-center text-title-2 text-navy-900">
          {title}
        </Text>
        <Text className="text-center text-callout text-gray-500">{body}</Text>
      </View>
      <Button
        label={action}
        onPress={onAction}
        loading={busy}
        size="lg"
        testID={`${testID}-action`}
      />
    </View>
  );
}

// The skeleton's bubbles: alternating sides and widths, as a short conversation would sit.
const SKELETON_BUBBLES = [
  { side: "theirs", width: "62%" },
  { side: "mine", width: "48%" },
  { side: "theirs", width: "70%" },
  { side: "mine", width: "40%" },
] as const;
const SKELETON_BUBBLE_HEIGHT = 44;

/** Bubble shapes where the conversation will be: nothing jumps when it arrives. */
export function ChatSkeleton() {
  const { t } = useTranslation();
  return (
    <View
      accessible
      accessibilityRole="progressbar"
      accessibilityLabel={t("chat.loading")}
      className="flex-1 justify-end gap-3 px-4 py-4"
      testID="chat-loading"
    >
      {SKELETON_BUBBLES.map(({ side, width }, index) => (
        <View key={index} className={side === "mine" ? "items-end" : "items-start"}>
          <View style={{ width }}>
            <Skeleton height={SKELETON_BUBBLE_HEIGHT} radius="lg" />
          </View>
        </View>
      ))}
    </View>
  );
}
