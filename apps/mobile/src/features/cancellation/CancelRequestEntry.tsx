import { useQuery, useQueryClient } from "@tanstack/react-query";
import { router } from "expo-router";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActivityIndicator, Alert, Pressable, Text } from "react-native";

import { useSession, useSessionGeneration } from "@/api";
import { showToast } from "@/components/ui";
import { myRequestQueryOptions } from "@/features/quotes/useMyRequest";
import { tokens } from "@/theme";

import { cancelRequest, mayCancelRequest, requestCancelFailureOf } from "./api";

type CancelRequestEntryProps = { requestId: string };

/**
 * "Cancel request" on the request's screen (`/requests/[id]`), a quiet text action shown only while
 * the API's request status says it may be cancelled (sent, no quote accepted yet: #652). It asks
 * first, then cancels for free (nothing was paid) and goes back to where the customer came from.
 * Once a quote is accepted the job's own cancel takes over, with its fee rule. The status is read
 * fresh when the screen opens; a refusal (a quote accepted meanwhile) reads it again and says so.
 */
export function CancelRequestEntry({ requestId }: CancelRequestEntryProps) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const generation = useSessionGeneration();
  const signedIn = useSession().status === "signedIn";
  // The status changes after the send: read it on every visit, unlike the rest of the request.
  const request = useQuery({
    ...myRequestQueryOptions(requestId),
    staleTime: 0,
    enabled: signedIn,
  });
  const [sending, setSending] = useState(false);
  const asking = useRef(false);

  if (request.data === undefined || !mayCancelRequest(request.data.status)) return null;

  const send = async () => {
    setSending(true);
    try {
      await cancelRequest(client, requestId, generation);
      showToast({ message: t("cancellation.request.done"), tone: "success" });
      if (router.canGoBack()) router.back();
      else router.dismissTo("/");
    } catch (error) {
      const failure = requestCancelFailureOf(error);
      if (failure === null) return;
      if (failure === "closed") void request.refetch();
      showToast({ message: t(`cancellation.request.failure.${failure}`), tone: "danger" });
    } finally {
      setSending(false);
    }
  };

  const confirm = () => {
    if (asking.current || sending) return;
    asking.current = true;
    const answered = () => {
      asking.current = false;
    };
    Alert.alert(
      t("cancellation.request.title"),
      t("cancellation.request.body"),
      [
        { text: t("cancellation.request.keep"), style: "cancel", onPress: answered },
        {
          text: t("cancellation.request.confirm"),
          style: "destructive",
          onPress: () => {
            answered();
            void send();
          },
        },
      ],
      // Back or a tap outside closes it on Android, the same as Keep.
      { cancelable: true, onDismiss: answered },
    );
  };

  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ busy: sending, disabled: sending }}
      disabled={sending}
      onPress={confirm}
      className="min-h-12 flex-row items-center gap-2 self-start"
      testID="request-cancel"
    >
      <Text className="text-callout font-semibold text-navy-900 underline">
        {t("cancellation.request.entry")}
      </Text>
      {sending ? <ActivityIndicator size="small" color={tokens.colors["navy-900"]} /> : null}
    </Pressable>
  );
}
