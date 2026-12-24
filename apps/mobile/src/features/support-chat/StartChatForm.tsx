import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Platform, Text, View } from "react-native";

import { sessionGeneration } from "@/api";
import { announce, Button, Input, showToast } from "@/components/ui";
import { lengthCounter } from "@/features/request/counter";

import { endedWithSession, startFailure, SUBJECT_MAX, useStartChat, type SupportChat } from "./api";
import { chatLabel } from "./format";

/** What the field says under it: nothing typed, or a subject the API refused. */
type FieldError = "missing" | "invalid";

/**
 * Starts a conversation with the team: one field, its subject, and Start. Shown while the pro has
 * no conversation going; the one that starts takes this form's place at the top of the list.
 *
 * - A subject the API refuses (422) is said under the field; too many starts (429), no connection
 *   and anything else are a toast, and the subject stays.
 * - A start that may have gone through (no answer in time, or a 409) is settled by the list before
 *   anything is said (`useStartChat`): a conversation found going takes the form's place, and a
 *   second one is never offered in its stead.
 * - One start at a time: a second tap in the same frame sends nothing.
 * - A start that ends with its session (a sign-out while it is on its way) says nothing.
 *
 * `onStarted` hears the conversation that is going once a start has settled.
 */
export function StartChatForm({ onStarted }: { onStarted: (chat: SupportChat) => void }) {
  const { t } = useTranslation();
  const [subject, setSubject] = useState("");
  const [fieldError, setFieldError] = useState<FieldError | null>(null);
  const { mutateAsync, isPending } = useStartChat();
  // Closed at the tap, before the mutation says it is pending.
  const sending = useRef(false);

  // Said under the field: Android reads that line as it appears (a live region), VoiceOver is told.
  const refuse = (error: FieldError) => {
    setFieldError(error);
    if (Platform.OS === "ios") announce(t(`supportChat.start.${error}`));
  };

  // Awaited here, not left to the mutation's callbacks: those are dropped once the form is gone,
  // and it is gone as soon as the list shows the conversation.
  const submit = async () => {
    if (sending.current) return;
    const trimmed = subject.trim();
    if (trimmed.length === 0) {
      refuse("missing");
      return;
    }
    sending.current = true;
    try {
      const { chat, created } = await mutateAsync({
        subject: trimmed,
        generation: sessionGeneration(),
      });
      announce(created ? t("supportChat.start.started") : chatLabel(t, chat, Date.now()));
      onStarted(chat);
    } catch (error) {
      if (endedWithSession(error)) return;
      const failure = startFailure(error);
      if (failure === "invalid") {
        refuse("invalid");
      } else {
        showToast({ message: t(`supportChat.start.failed.${failure}`), tone: "danger" });
      }
    } finally {
      sending.current = false;
    }
  };

  return (
    <View className="gap-4" testID="support-chat-start">
      <Text accessibilityRole="header" className="text-headline text-navy-900">
        {t("supportChat.start.title")}
      </Text>
      <Input
        label={t("supportChat.start.subject")}
        value={subject}
        onChangeText={(text) => {
          setSubject(text);
          setFieldError(null);
        }}
        hint={t("supportChat.start.hint")}
        error={fieldError ? t(`supportChat.start.${fieldError}`) : undefined}
        counter={lengthCounter(t, subject.length, SUBJECT_MAX)}
        maxLength={SUBJECT_MAX}
        autoCapitalize="sentences"
        returnKeyType="send"
        submitBehavior="blurAndSubmit"
        onSubmitEditing={() => void submit()}
        disabled={isPending}
        testID="support-chat-subject"
      />
      <Button
        label={t("supportChat.start.action")}
        onPress={() => void submit()}
        loading={isPending}
        testID="support-chat-start-action"
      />
    </View>
  );
}
