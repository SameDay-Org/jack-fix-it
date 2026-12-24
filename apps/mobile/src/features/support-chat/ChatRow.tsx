import { useTranslation } from "react-i18next";
import { Text, View } from "react-native";

import { Card, StatusBadge, StatusBadgeSkeleton, TextSkeleton } from "@/components/ui";

import { isActive, type SupportChat } from "./api";
import { chatLabel, countText, startedDay, STATUS_TONE } from "./format";

export type ChatRowProps = {
  chat: SupportChat;
  /** When the answer came in: the day reads "Today" or "Yesterday" against it. */
  now: number;
  /** Opens the conversation. */
  onPress: (chat: SupportChat) => void;
};

/**
 * One conversation with the team: its subject, where it stands (a chip whose words carry the
 * status), the day it started and what is unread. The one that is going (waiting or open) shows
 * how many of the team's messages are unread; a closed one keeps a dot. A button to assistive
 * technology, read as one line; a tap opens the conversation.
 */
export function ChatRow({ chat, now, onPress }: ChatRowProps) {
  const { t } = useTranslation();
  const active = isActive(chat);
  const testID = `support-chat-${chat.id}`;
  return (
    <Card
      onPress={() => onPress(chat)}
      accessibilityLabel={chatLabel(t, chat, now)}
      testID={testID}
    >
      <View className="gap-2">
        <View className="flex-row items-start gap-3">
          <Text className="flex-1 text-headline text-navy-900" testID={`${testID}-subject`}>
            {chat.subject}
          </Text>
          {chat.unread_count === 0 ? null : active ? (
            <View
              className="min-h-6 min-w-6 items-center justify-center rounded-pill bg-green-500 px-1.5"
              testID={`${testID}-unread`}
            >
              <Text className="text-caption font-semibold text-navy-900">
                {countText(chat.unread_count)}
              </Text>
            </View>
          ) : (
            // Level with the subject's first line.
            <View className="h-6 justify-center" testID={`${testID}-unread`}>
              <View className="h-2.5 w-2.5 rounded-pill bg-green-500" />
            </View>
          )}
        </View>
        <View className="flex-row flex-wrap items-center gap-x-3 gap-y-1">
          <StatusBadge
            label={t(`supportChat.status.${chat.status}`)}
            tone={STATUS_TONE[chat.status]}
            testID={`${testID}-status`}
          />
          <Text className="text-footnote text-gray-500">{startedDay(t, chat, now)}</Text>
        </View>
        {chat.status === "requested" ? (
          <Text className="text-callout text-gray-500" testID={`${testID}-waiting`}>
            {t("supportChat.waiting")}
          </Text>
        ) : null}
      </View>
    </Card>
  );
}

/** A row's placeholder with the loaded row's lines, hidden from assistive technology. */
export function ChatRowSkeleton({ testID }: { testID?: string }) {
  const { t } = useTranslation();
  return (
    <Card testID={testID}>
      <View
        accessibilityElementsHidden
        importantForAccessibility="no-hide-descendants"
        className="gap-2"
      >
        <TextSkeleton type="headline" width="70%" />
        <View className="flex-row flex-wrap items-center gap-x-3 gap-y-1">
          <StatusBadgeSkeleton label={t("supportChat.status.closed")} />
          <TextSkeleton type="footnote" width="25%" className="flex-1" />
        </View>
      </View>
    </Card>
  );
}
