import { useQuery, useQueryClient } from "@tanstack/react-query";
import { router, useIsFocused } from "expo-router";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActivityIndicator, Alert, Pressable, Text } from "react-native";

import { useSession, useSessionGeneration } from "@/api";
import { showToast } from "@/components/ui";
import { myRequestQueryKey, myRequestQueryOptions } from "@/features/quotes/useMyRequest";
import {
  quotesQueryOptions,
  useRefetchOnReturn,
  type CustomerQuoteList,
} from "@/features/quotes/useRequestQuotes";
import { tokens } from "@/theme";

import {
  cancelRequest,
  mayCancelRequest,
  recordCancelRefused,
  requestCancelFailureOf,
  rereadAfterUnansweredCancel,
  useCancelRefusedAt,
  type RequestCancelFailure,
} from "./api";

type CancelRequestEntryProps = { requestId: string };

const hasAccepted = (list: CustomerQuoteList): boolean =>
  list.items.some((quote) => quote.status === "accepted");

/** Whether the screen holding it is the one in front; true outside a navigator. */
function useScreenFocused(): boolean {
  // The kit's Notice does the same: useIsFocused reads the focus context first, then throws when
  // there is none (a test, a screen outside a route), so the hook order never changes.
  try {
    return useIsFocused();
  } catch {
    return true;
  }
}

/**
 * "Cancel request" on the request's screen (`/requests/[id]`), a quiet text action shown only while
 * the API's request status says it may be cancelled (sent, no quote accepted yet: #652). It asks
 * first, then cancels for free (nothing was paid) and goes back to where the customer came from.
 * Once a quote is accepted the job's own cancel takes over, with its fee rule.
 *
 * The status is read on every visit, again whenever the screen comes back into focus or the app to
 * the foreground, and after an accept; a quote accepted on this screen withdraws the action at once.
 * It shows only while the request's latest read succeeded: a failed read never offers it from the
 * status cached before. A refusal (409/404) is kept for the session (`recordCancelRefused`), so the
 * action stays back, on this screen and on the request reopened, until a read lands after it. A
 * cancel that got no answer may still have gone through: the request is read again before the
 * customer is told anything, and they are never told that nothing was cancelled. Only the screen
 * that sent the cancel goes back, and only while it is in front: a late answer leaves alone
 * whatever the customer moved on to.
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
  useRefetchOnReturn(request.refetch, signedIn);
  // The quote list's own cache, read without fetching: an accept writes its answer there first.
  const accepted =
    useQuery({ ...quotesQueryOptions(requestId), select: hasAccepted, enabled: false }).data ===
    true;
  const [sending, setSending] = useState(false);
  // When the API last refused the cancel: the action stays back until a read lands after it.
  const refusedAt = useCancelRefusedAt(requestId);
  const asking = useRef(false);

  // A cancel's answer navigates only this screen, while mounted, in front and on the request the
  // cancel was sent for.
  const mounted = useRef(false);
  const focusedNow = useRef(true);
  const requestNow = useRef(requestId);
  const focused = useScreenFocused();
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    focusedNow.current = focused;
    requestNow.current = requestId;
  }, [focused, requestId]);

  const held = refusedAt !== null && request.dataUpdatedAt < refusedAt;
  // `success` only while the latest read succeeded: after a failed one the cached status is old.
  if (request.status !== "success" || !mayCancelRequest(request.data.status) || accepted || held) {
    return null;
  }

  const cancelled = (sentFor: string) => {
    showToast({ message: t("cancellation.request.done"), tone: "success" });
    if (!mounted.current || !focusedNow.current || requestNow.current !== sentFor) return;
    if (router.canGoBack()) router.back();
    else router.dismissTo("/");
  };

  const closed = () =>
    showToast({ message: t("cancellation.request.failure.closed"), tone: "danger" });

  // No answer, or a 5xx: what the request reads now decides what the customer is told.
  const unanswered = async (sentFor: string, failure: RequestCancelFailure) => {
    const outcome = await rereadAfterUnansweredCancel(client, sentFor, generation);
    if (outcome === "cancelled") cancelled(sentFor);
    else if (outcome === "closed") closed();
    else if (outcome === "unconfirmed") {
      showToast({ message: t(`cancellation.request.failure.${failure}`), tone: "danger" });
    }
  };

  const send = async () => {
    const sentFor = requestId;
    setSending(true);
    try {
      await cancelRequest(client, sentFor, generation);
      cancelled(sentFor);
    } catch (error) {
      const failure = requestCancelFailureOf(error);
      if (failure === "closed") {
        recordCancelRefused(client, sentFor, generation);
        void client.refetchQueries({ queryKey: myRequestQueryKey(sentFor), exact: true });
        closed();
      } else if (failure === "rateLimited") {
        showToast({ message: t("cancellation.request.failure.rateLimited"), tone: "danger" });
      } else if (failure !== null) {
        await unanswered(sentFor, failure);
      }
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
