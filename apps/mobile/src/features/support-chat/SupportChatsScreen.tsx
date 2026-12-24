import type { NavigationProp, ParamListBase } from "expo-router/react-navigation";
import { useLocalSearchParams, useNavigation } from "expo-router";
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { FlatList, KeyboardAvoidingView, RefreshControl, Text, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { Screen, showToast } from "@/components/ui";
import { BackButton } from "@/features/auth/components/BackButton";
import { RetryNotice } from "@/features/opportunities/RetryNotice";
import { StateCard } from "@/features/opportunities/StateCard";
import { useGuardedPush, useLinkParam } from "@/features/quotes/navigation";
import { useRefetchOnReturn, useSettledError } from "@/features/quotes/useRequestQuotes";
import { tokens } from "@/theme";

import {
  chatsFailure,
  endedWithSession,
  flattenChats,
  isActive,
  useRefreshSupportChats,
  useSupportChats,
  type SupportChat,
} from "./api";
import { ChatRow, ChatRowSkeleton } from "./ChatRow";
import { linkedChatHref, supportChatHref } from "./links";
import { StartChatForm } from "./StartChatForm";

const ACCOUNT = "/account";
/** The past conversations' placeholders under the top one's, about a small phone's worth. */
const SKELETON_ROWS = 2;
/** How far from the end (in list heights) the next page is asked for. */
const END_REACHED_THRESHOLD = 0.5;

const Separator = () => <View className="h-3" />;

/**
 * The pro's conversations with the team (#740), pushed from the Account tab's Live chat row.
 *
 * On top, the conversation that is going (waiting for the team, or open) with what is unread in
 * it; with none going, the form that starts one takes its place. Below, the past conversations,
 * newest first, a page per cursor as the pro nears the end. A pull asks for the first page alone;
 * focus and foreground ask again for the rows on screen. Every state is designed: skeletons,
 * nothing yet, offline, too many tries, an error with a retry, and a next page that failed under
 * the rows already loaded.
 *
 * A tap on a conversation opens it over the list (#741), and so does one that starts, unless the
 * pro has left meanwhile. A link to a conversation lands here first (`chat`), so Back from it shows
 * the list; and a closed conversation's "Start a new conversation" comes back to the form (`start`).
 */
export function SupportChatsScreen() {
  const { t } = useTranslation();
  const { top } = useSafeAreaInsets();
  const query = useSupportChats();
  const { data, error, refetch, isFetching, dataUpdatedAt } = query;
  const { fetchNextPage, hasNextPage, isFetchingNextPage, isFetchNextPageError } = query;
  const refreshFirstPage = useRefreshSupportChats();
  const shownError = useSettledError(data, error);
  useRefetchOnReturn(refetch);
  const [pulling, setPulling] = useState(false);
  const chats = useMemo(() => flattenChats(data), [data]);
  // One at a time, and a new one starts only after the last closed: it is the newest.
  const active = chats.find(isActive);
  const past = useMemo(() => chats.filter((chat) => !isActive(chat)), [chats]);
  const listRef = useRef<FlatList<SupportChat>>(null);
  const navigation = useNavigation();
  const push = useGuardedPush();
  useLinkParam("chat", linkedChatHref);
  useShowForm(listRef);

  const open = useCallback((chat: SupportChat) => push(supportChatHref(chat.id)), [push]);
  const openStarted = (chat: SupportChat) => {
    if (navigation.isFocused()) open(chat);
  };

  // A pull that fails over rows already on screen keeps them and says why in a toast; with
  // nothing on screen the error state says it instead.
  const refresh = async () => {
    const shown = data !== undefined;
    setPulling(true);
    try {
      await refreshFirstPage();
    } catch (failed) {
      if (shown && !endedWithSession(failed)) {
        showToast({
          message: t(`supportChat.refreshFailed.${chatsFailure(failed)}`),
          tone: "danger",
        });
      }
    } finally {
      setPulling(false);
    }
  };

  // Nearing the end asks for the next page once. Not while a refresh is under way: the next page
  // would cancel it and grow from the old rows. After a failed page the retry is the pro's.
  const loadMore = () => {
    if (hasNextPage && !isFetching && !isFetchNextPageError) void fetchNextPage();
  };

  const failure = chatsFailure(shownError);
  const header = (
    <View className="gap-6 pb-6 pt-2">
      <View className="gap-2">
        <BackButton fallbackHref={ACCOUNT} />
        <Text accessibilityRole="header" className="text-title-1 text-navy-900">
          {t("supportChat.title")}
        </Text>
        <Text className="text-callout text-gray-500">{t("supportChat.intro")}</Text>
      </View>
      {data === undefined ? null : active ? (
        <ChatRow chat={active} now={dataUpdatedAt} onPress={open} />
      ) : (
        <StartChatForm onStarted={openStarted} />
      )}
      {past.length > 0 ? (
        <Text accessibilityRole="header" className="text-headline text-navy-900">
          {t("supportChat.past")}
        </Text>
      ) : null}
    </View>
  );

  return (
    <Screen bar="light" testID="support-chats-screen">
      <KeyboardAvoidingView
        // The form is in the list's header. Padding on both platforms: the app draws edge to edge
        // on Android, where the window no longer resizes for the keyboard. It measures itself from
        // the content area, which `Screen` starts below the status bar: the offset adds that back.
        behavior="padding"
        keyboardVerticalOffset={top}
        className="flex-1"
        testID="support-chats-keyboard-avoider"
      >
        <FlatList
          ref={listRef}
          testID="support-chats-list"
          data={past}
          keyExtractor={(chat) => chat.id}
          renderItem={({ item }) => <ChatRow chat={item} now={dataUpdatedAt} onPress={open} />}
          ListHeaderComponent={header}
          ListEmptyComponent={
            data === undefined && shownError === null ? (
              <View
                accessibilityElementsHidden
                importantForAccessibility="no-hide-descendants"
                className="gap-3"
                testID="support-chats-loading"
              >
                {Array.from({ length: SKELETON_ROWS + 1 }, (_, index) => (
                  <ChatRowSkeleton key={index} />
                ))}
              </View>
            ) : data === undefined ? (
              <StateCard
                title={t(`supportChat.failure.${failure}.title`)}
                body={t(`supportChat.failure.${failure}.body`)}
                action={t("supportChat.retry")}
                onAction={() => void refetch()}
                busy={isFetching}
                testID={`support-chats-error-${failure}`}
              />
            ) : active ? undefined : (
              // Nothing at all yet: the form above is the way in.
              <StateCard
                title={t("supportChat.empty.title")}
                body={t("supportChat.empty.body")}
                testID="support-chats-empty"
              />
            )
          }
          ListFooterComponent={
            isFetchingNextPage ? (
              <View
                accessible
                accessibilityRole="progressbar"
                accessibilityLabel={t("supportChat.loading")}
                className="pt-3"
                testID="support-chats-next-page"
              >
                <ChatRowSkeleton />
              </View>
            ) : isFetchNextPageError ? (
              // The loaded rows stay; the retry asks for the same cursor again.
              <View className="pt-4">
                <RetryNotice
                  message={t("supportChat.more.failed")}
                  action={t("supportChat.retry")}
                  onRetry={() => void fetchNextPage()}
                  testID="support-chats-next-page-error"
                />
              </View>
            ) : undefined
          }
          onEndReached={loadMore}
          onEndReachedThreshold={END_REACHED_THRESHOLD}
          ItemSeparatorComponent={Separator}
          // The form's Start takes its tap with the keyboard up.
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag"
          contentContainerClassName="flex-grow px-4 pb-6"
          refreshControl={
            <RefreshControl
              refreshing={pulling}
              onRefresh={() => void refresh()}
              tintColor={tokens.colors["navy-900"]}
              colors={[tokens.colors["navy-900"]]}
            />
          }
        />
      </KeyboardAvoidingView>
    </Screen>
  );
}

/** Scrolls the list up to the form that starts a conversation when `start` asks for it, once. */
function useShowForm(listRef: RefObject<FlatList<SupportChat> | null>) {
  const { start } = useLocalSearchParams<{ start?: string }>();
  const navigation = useNavigation<NavigationProp<ParamListBase>>();
  useEffect(() => {
    if (start === undefined) return;
    navigation.setParams({ start: undefined });
    listRef.current?.scrollToOffset({ offset: 0, animated: false });
  }, [listRef, navigation, start]);
}
