import { useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import {
  ActivityIndicator,
  FlatList,
  Text,
  View,
  type LayoutChangeEvent,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from "react-native";
import { useReducedMotion } from "react-native-reanimated";

import { Button } from "@/components/ui";
import { tokens } from "@/theme";

import { MessageRow, type MessageRowProps } from "./MessageRow";
import type { Row, ThreadMessage } from "./thread";
import type { OlderPages, OlderState } from "./threadApi";
import type { useNewestVisible } from "./useNewestVisible";

// The list keeps what is on screen in place when a message lands below it, unless the reader is
// this close to the newest one: then it follows down to it.
const FOLLOW_NEWEST_WITHIN = 48;
// The list's padding under its first row, in dp (its `py-4`): the newest-visible check counts it
// (#74 round 2).
export const LIST_EDGE = 16;
const MAINTAIN_POSITION = { minIndexForVisible: 0, autoscrollToTopThreshold: FOLLOW_NEWEST_WITHIN };

/**
 * Where a thread's list is scrolled, and the way down to its newest message after a send
 * (`toNewest`). The screen keeps it, so it outlives the list while the thread is empty.
 */
export function useThreadScroll() {
  const listRef = useRef<FlatList<Row<ThreadMessage>>>(null);
  // A send near the newest waits for its bubble's row before gliding down to it (#492).
  const toNewestOnLayout = useRef(false);
  // How far up from the newest message the reader is, and the list's height, in dp.
  const scrolledUp = useRef(0);
  const viewport = useRef(0);
  // A send from further up starts the list again, at the newest message (#492).
  const [listKey, setListKey] = useState(0);
  const reduceMotion = useReducedMotion();

  // The new bubble shows at the newest message, at the bottom (#492). The list keeps what is on
  // screen in place while rows come and go (`maintainVisibleContentPosition`), and that undoes a
  // scroll asked too early or from too far: before the bubble's row exists, the list holds the
  // older messages for it; from more than a screen up, the rows mounting on the way do the same.
  const toNewest = () => {
    if (scrolledUp.current > viewport.current) {
      // Further up: the list starts again, at the newest message, where the new bubble is.
      scrolledUp.current = 0;
      setListKey((key) => key + 1);
      return;
    }
    // Within a screen of it: down once the bubble's row is laid out.
    toNewestOnLayout.current = true;
  };

  const onContentSizeChange = () => {
    if (!toNewestOnLayout.current) return;
    toNewestOnLayout.current = false;
    // Without the glide under Reduce Motion.
    listRef.current?.scrollToOffset({ offset: 0, animated: !reduceMotion });
  };
  const onScroll = (event: NativeSyntheticEvent<NativeScrollEvent>) => {
    scrolledUp.current = event.nativeEvent.contentOffset.y;
  };
  const onLayout = (event: LayoutChangeEvent) => {
    viewport.current = event.nativeEvent.layout.height;
  };

  return { listRef, toNewest, listKey, onContentSizeChange, onScroll, onLayout };
}

export type ThreadListProps = Omit<MessageRowProps, "row"> & {
  /** The conversation newest first (`threadRows`). */
  rows: Row<ThreadMessage>[];
  listRef: RefObject<FlatList<Row<ThreadMessage>> | null>;
  scroll: Omit<ReturnType<typeof useThreadScroll>, "listRef" | "toNewest">;
  /** What the list reports to `useNewestVisible`, given `LIST_EDGE` as its inset. */
  visible: ReturnType<typeof useNewestVisible>;
  older: OlderPages;
  /** Whether there are older messages to load. */
  more: boolean;
  /** Said over the first message once there are none. */
  start: string;
};

/** A thread's bubbles, newest at the bottom (the list is upside down), older ones as it scrolls up. */
export function ThreadList({
  rows,
  listRef,
  scroll,
  visible,
  older,
  more,
  start,
  ...bubble
}: ThreadListProps) {
  return (
    <FlatList
      key={scroll.listKey}
      ref={listRef}
      inverted
      data={rows}
      keyExtractor={(row) => row.key}
      // Each row reports its height: whether local bubbles cover the newest message (#74 r2).
      renderItem={({ item }) => (
        <View onLayout={visible.onRowLayout(item.key)} testID={`chat-row-${item.key}`}>
          <MessageRow row={item} {...bubble} />
        </View>
      )}
      // Pages load on their own only from rest: after a failure the footer's button asks again,
      // or the footer's changing height would ask again and again.
      onEndReached={() => {
        if (older.state === "idle") void older.load();
      }}
      onEndReachedThreshold={0.5}
      maintainVisibleContentPosition={MAINTAIN_POSITION}
      onContentSizeChange={scroll.onContentSizeChange}
      viewabilityConfigCallbackPairs={visible.pairs}
      onScroll={(event) => {
        scroll.onScroll(event);
        visible.onScroll(event);
      }}
      onLayout={(event) => {
        scroll.onLayout(event);
        visible.onLayout(event);
      }}
      keyboardShouldPersistTaps="handled"
      keyboardDismissMode="interactive"
      contentContainerClassName="px-4 py-4"
      ListFooterComponent={
        <ThreadStart more={more} start={start} state={older.state} onLoad={older.load} />
      }
      testID="chat-list"
    />
  );
}

/**
 * The top of the conversation (the list's footer, the list being upside down): the way to older
 * messages while there are some, else where the conversation starts.
 */
function ThreadStart({
  more,
  start,
  state,
  onLoad,
}: {
  more: boolean;
  start: string;
  state: OlderState;
  onLoad: () => Promise<void>;
}) {
  const { t } = useTranslation();
  if (!more) {
    return <Text className="px-6 pb-2 pt-4 text-center text-footnote text-gray-500">{start}</Text>;
  }
  if (state === "loading") {
    return (
      <View
        accessible
        accessibilityRole="progressbar"
        accessibilityLabel={t("chat.loading")}
        className="min-h-12 items-center justify-center"
        testID="chat-older-loading"
      >
        <ActivityIndicator color={tokens.colors["navy-900"]} />
      </View>
    );
  }
  return (
    <View className="items-center gap-1 pb-2" testID="chat-older">
      {state === "failed" ? (
        <Text accessibilityLiveRegion="polite" className="text-footnote text-danger">
          {t("chat.older.failed")}
        </Text>
      ) : null}
      <Button
        variant="ghost"
        label={state === "failed" ? t("chat.older.retry") : t("chat.older.load")}
        onPress={() => void onLoad()}
        testID="chat-older-load"
      />
    </View>
  );
}
