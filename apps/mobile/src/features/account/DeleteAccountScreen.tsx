import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { KeyboardAvoidingView, Linking, Pressable, ScrollView, Text, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { ApiError, apiPost, logout, sessionGeneration, useSession } from "@/api";
import { Button, Notice, PasswordInput, Screen, showToast } from "@/components/ui";
import { backToPrevious, BackButton } from "@/features/auth/components/BackButton";

const ACCOUNT = "/account";
const SUPPORT_EMAIL = "support@johngotit.com";

/** The API's 409 codes, each with its own sentence (the codes themselves are never shown). */
type BlockedReason =
  | "activeJob"
  | "openDispute"
  | "refundPending"
  | "paymentInProgress"
  | "payoutPending"
  | "activeQuote";
const BLOCKED_REASONS = new Map<string, BlockedReason>([
  ["active_job", "activeJob"],
  ["open_dispute", "openDispute"],
  ["refund_pending", "refundPending"],
  ["payment_in_progress", "paymentInProgress"],
  ["payout_pending", "payoutPending"],
  ["active_quote", "activeQuote"],
]);

type DeleteFailure =
  | { kind: "wrongPassword" }
  | { kind: "blocked"; reason: BlockedReason }
  | { kind: "rateLimited" | "staff" }
  /** No answer, or an answer that is not a refusal: the deletion may or may not have happened. */
  | { kind: "unknown" };

/**
 * What a refusal says. Only the API's own refusals (a wrong password, a 409, a 429, a staff
 * account) mean nothing was deleted; any other failure (no answer, a timeout, a 5xx) does not
 * tell us, so the screen never claims either way.
 */
function failureOf(error: unknown): DeleteFailure {
  if (error instanceof ApiError) {
    if (error.status === 403 && error.code === "invalid_password") {
      return { kind: "wrongPassword" };
    }
    if (error.status === 403 && error.code === "staff_account") return { kind: "staff" };
    const reason = error.status === 409 && error.code ? BLOCKED_REASONS.get(error.code) : undefined;
    if (reason) return { kind: "blocked", reason };
    if (error.status === 429) return { kind: "rateLimited" };
  }
  return { kind: "unknown" };
}

/**
 * "Delete account" (`/account/delete`, the store's in-app deletion): what goes and what stays,
 * then the current password. Delete sends `POST /v1/me/delete`; a 204 ends every session, so the
 * app signs out here and welcome confirms it. Cancel goes back. Each refusal says what to do
 * next and keeps the account as it is.
 */
export function DeleteAccountScreen() {
  const { t } = useTranslation();
  const { top } = useSafeAreaInsets();
  const role = useSession().user?.role;
  const [password, setPassword] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<DeleteFailure | null>(null);
  const inFlight = useRef(false);

  const submit = async () => {
    setChecked(true);
    // One request at a time: a second press (or Return) while it is in flight sends nothing. The
    // flag stays up after a 204, since the screen is leaving.
    if (password.length === 0 || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailure(null);
    try {
      await apiPost("/v1/me/delete", { password }, { auth: true, generation: sessionGeneration() });
    } catch (error) {
      // The secret is not kept after an attempt: each retry needs it typed again.
      setPassword("");
      inFlight.current = false;
      setFailure(failureOf(error));
      setBusy(false);
      return;
    }
    setPassword("");
    // Every session is ended on the server: the local one is cleared the way a sign-out is.
    showToast({ message: t("account.delete.done"), tone: "neutral" });
    try {
      await logout();
    } catch {
      // The stored token could not be deleted: welcome says so (cleanupPending).
    }
  };

  const passwordError =
    failure?.kind === "wrongPassword"
      ? t("account.delete.wrongPassword")
      : checked && password.length === 0
        ? t("account.delete.passwordMissing")
        : undefined;

  const notice =
    failure && failure.kind !== "wrongPassword"
      ? failure.kind === "blocked"
        ? {
            title: t("account.delete.blocked.title"),
            body: t(`account.delete.blocked.${failure.reason}`),
          }
        : {
            title: t(`account.delete.failure.${failure.kind}.title`),
            body: t(`account.delete.failure.${failure.kind}.body`),
          }
      : null;

  return (
    <Screen bar="light" testID="delete-account-screen">
      <KeyboardAvoidingView
        // Padding on both platforms: the app draws edge to edge on Android, where the window no
        // longer resizes for the keyboard; the offset adds back the status bar `Screen` sits under.
        behavior="padding"
        keyboardVerticalOffset={top}
        className="flex-1"
      >
        <ScrollView
          contentContainerClassName="flex-grow gap-6 px-4 pb-6 pt-2"
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag"
          testID="delete-account-form"
        >
          <BackButton fallbackHref={ACCOUNT} />
          <View className="gap-2">
            <Text accessibilityRole="header" className="text-title-1 text-navy-900">
              {t("account.delete.title")}
            </Text>
            <Text className="text-body text-gray-500">{t("account.delete.intro")}</Text>
          </View>

          <View className="gap-2" testID="delete-removed">
            <Text accessibilityRole="header" className="text-headline text-navy-900">
              {t("account.delete.removedTitle")}
            </Text>
            <Text className="text-body text-navy-900">{t("account.delete.removed")}</Text>
            {role === "customer" ? (
              <Text className="text-body text-navy-900">{t("account.delete.removedRequests")}</Text>
            ) : null}
          </View>

          <View className="gap-2" testID="delete-kept">
            <Text accessibilityRole="header" className="text-headline text-navy-900">
              {t("account.delete.keptTitle")}
            </Text>
            <Text className="text-body text-navy-900">{t("account.delete.kept")}</Text>
          </View>

          <PasswordInput
            label={t("account.delete.password")}
            value={password}
            onChangeText={(next) => {
              setPassword(next);
              setFailure(null);
            }}
            error={passwordError}
            invalid={passwordError !== undefined}
            disabled={busy}
            textContentType="password"
            autoComplete="current-password"
            importantForAutofill="yes"
            returnKeyType="done"
            submitBehavior="blurAndSubmit"
            onSubmitEditing={() => void submit()}
            testID="delete-password"
          />

          {notice ? (
            <Notice tone="danger" title={notice.title} body={notice.body} testID="delete-failure" />
          ) : null}

          <View className="gap-3">
            <Button
              label={t("account.delete.cancel")}
              variant="secondary"
              size="lg"
              disabled={busy}
              onPress={() => backToPrevious(ACCOUNT)}
              testID="delete-cancel"
            />
            <Button
              label={t("account.delete.confirm")}
              variant="danger"
              size="lg"
              loading={busy}
              onPress={() => void submit()}
              testID="delete-confirm"
            />
          </View>

          <View className="gap-1" testID="delete-support">
            <Text className="text-callout text-gray-500">{t("account.delete.supportLead")}</Text>
            {/* The link is a 48 dp target: the text alone is about 20 dp tall. */}
            <Pressable
              accessibilityRole="link"
              className="min-h-12 justify-center self-start"
              onPress={() =>
                void Linking.openURL(`mailto:${SUPPORT_EMAIL}`).catch(() =>
                  showToast({ message: t("account.delete.supportFailed"), tone: "danger" }),
                )
              }
              testID="delete-support-email"
            >
              <Text className="text-callout text-navy-900 underline">{SUPPORT_EMAIL}</Text>
            </Pressable>
          </View>
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}
