import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ScrollView, Text, View } from "react-native";

import { logout, useSession, useSessionGeneration } from "@/api";
import { Button, Screen, Skeleton, TextSkeleton } from "@/components/ui";
import {
  documentsLeft,
  LEGAL_LABEL_KEYS,
  legalKindsFor,
  termsFailure,
  termsQueryKey,
  termsQueryOptions,
  useAcceptTerms,
} from "@/features/legal";

import { ConsentCheck } from "./components/ConsentCheck";
import type { SignUpRole } from "./roles";

/** The placeholders' sizes: the large button's height (`min-h-14`) and the consent's box. */
const BUTTON_HEIGHT = 56;
const BOX_SIDE = 24;

/**
 * What a signed-in account sees before any app screen while it has a document in force to accept
 * (`terms_required`): an account from before the versions were set, a version published since,
 * or a sign-up whose acceptance failed. It reads the documents in force and asks for the sign-up's
 * consent, its line and its 48 dp rows; "Agree and continue" accepts what is left, refreshes the
 * account and so opens the app. Nothing left (accepted meanwhile): the refresh alone, on its own.
 * Logging out is the other way out. The server refuses nothing meanwhile (old builds ignore the
 * flag): this screen is the enforcement, which is why the `(app)` layout puts it in place of
 * every screen, deep links and push taps included, which open once it lets the account through.
 */
export function TermsGate() {
  const { t } = useTranslation();
  const { user } = useSession();
  const generation = useSessionGeneration();
  // Agents and admins accept nothing (the API lists nothing for them), so never reach this.
  const role: SignUpRole = user?.role === "pro" ? "pro" : "customer";
  const kinds = legalKindsFor(user?.role);
  const queryClient = useQueryClient();
  const { mutate, reset, isIdle, isPending, isError, error } = useAcceptTerms();
  const [agreed, setAgreed] = useState(false);
  // Set at the Log out press. The sign-out first waits for this device's push token removal (up
  // to its timeout) with the session still current; from the press on, the gate stops: Agree is
  // disabled, the acceptance in flight is cancelled and sends nothing after it (`exit`), and no
  // account is read or stored. At the session level, `logout` publishes no account from the press
  // on (a token refresh landing meanwhile included), so the layout keeps the gate and the app
  // never opens on the way out.
  const [leaving, setLeaving] = useState(false);
  const [exit] = useState(() => new AbortController());
  // Leaving, the list is never asked again (the API client would refuse it too).
  const terms = useQuery({ ...termsQueryOptions(generation), enabled: !leaving });

  const documents = terms.data?.documents;
  const nothingLeft = documents !== undefined && documentsLeft(documents, kinds).length === 0;

  // Nothing left to accept: the account only needs refreshing, once per try (a retry resets it,
  // and reads the list again first).
  const reading = terms.isFetching;
  useEffect(() => {
    if (documents && nothingLeft && isIdle && !reading && !leaving) {
      mutate({ documents, kinds, generation, signal: exit.signal });
    }
  }, [documents, exit, generation, isIdle, kinds, leaving, mutate, nothingLeft, reading]);

  // Welcome shows once the sign-out has cleared memory and the cache; Log out is busy until then.
  // A failed local delete is surfaced there through `cleanupPending`, not here.
  const leave = () => {
    if (exit.signal.aborted) return;
    setLeaving(true);
    exit.abort();
    // A list on its way is dropped: nothing of a leaving session lands in the cache.
    void queryClient.cancelQueries({ queryKey: termsQueryKey(generation) });
    void logout().catch(() => undefined);
  };
  const agree = () => {
    if (!documents) return;
    mutate(
      { documents, kinds, generation, signal: exit.signal },
      // Read the list again after a failure (a version may have changed: 409 terms_not_current),
      // unless the account is leaving.
      { onError: () => void (exit.signal.aborted ? undefined : terms.refetch()) },
    );
  };
  const retry = () => {
    reset();
    void terms.refetch();
  };

  // The way out in every state, an acceptance or a refresh in flight included: the press cancels
  // that work and sends nothing after it (`leave`), and every call is pinned to this session's
  // generation, so an answer that lands after the sign-out is discarded by the API layer.
  const logOut = (
    <Button
      label={t("termsGate.logOut")}
      variant="ghost"
      loading={leaving}
      onPress={leave}
      testID="terms-gate-log-out"
    />
  );

  // Leaving, a stopped acceptance is no failure to show.
  const failed = isError && !leaving;
  if (terms.isError || (nothingLeft && failed)) {
    const failure = termsFailure(terms.isError ? terms.error : error);
    return (
      <GateFrame
        title={t(`termsGate.${failure}.title`)}
        lead={t(`termsGate.${failure}.body`)}
        actions={
          <>
            <Button
              label={t("termsGate.retry")}
              size="lg"
              loading={reading && !leaving}
              disabled={leaving}
              onPress={retry}
              testID="terms-gate-retry"
            />
            {logOut}
          </>
        }
      />
    );
  }

  const ready = documents !== undefined && !nothingLeft;
  return (
    <GateFrame
      title={t("termsGate.title")}
      lead={t("termsGate.lead")}
      actions={
        <>
          {ready && failed ? (
            <Text accessibilityLiveRegion="polite" className="text-callout text-danger">
              {t(`termsGate.notSaved.${termsFailure(error)}`)}
            </Text>
          ) : null}
          {ready ? (
            <Button
              label={t("termsGate.agree")}
              size="lg"
              // Two lines rather than an ellipsis at the largest text sizes.
              wrap
              disabled={!agreed || leaving}
              loading={isPending && !leaving}
              onPress={agree}
              testID="terms-gate-agree"
            />
          ) : (
            <Skeleton height={BUTTON_HEIGHT} radius="pill" testID="terms-gate-loading" />
          )}
          {logOut}
        </>
      }
    >
      {ready ? (
        <ConsentCheck
          role={role}
          checked={agreed}
          onChange={setAgreed}
          disabled={isPending || leaving}
          testID="terms-gate-consent"
        />
      ) : (
        <ConsentSkeleton role={role} />
      )}
    </GateFrame>
  );
}

/**
 * The gate's page: its accent, title and lead, then what it asks, scrolling at large text sizes;
 * its actions stay under it, in view on the smallest screen.
 */
function GateFrame({
  title,
  lead,
  children,
  actions,
}: {
  title: string;
  lead: string;
  children?: ReactNode;
  actions: ReactNode;
}) {
  return (
    <Screen bar="light" testID="terms-gate">
      <ScrollView contentContainerClassName="flex-grow justify-center gap-6 px-6 py-6">
        <View className="gap-3">
          <View className="h-1 w-12 rounded-pill bg-green-500" />
          <Text accessibilityRole="header" className="text-title-1 text-navy-900">
            {title}
          </Text>
          <Text className="text-body text-gray-500">{lead}</Text>
        </View>
        {children}
      </ScrollView>
      <View className="gap-2 px-6 pb-4 pt-3">{actions}</View>
    </Screen>
  );
}

/** The consent while the documents load: its line and rows as placeholders, the same height. */
function ConsentSkeleton({ role }: { role: SignUpRole }) {
  const { t } = useTranslation();
  return (
    <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      <View className="min-h-12 flex-row items-start">
        <View className="h-12 w-12 justify-center">
          <Skeleton height={BOX_SIDE} circle />
        </View>
        <View className="flex-1 py-3">
          <TextSkeleton type="callout" sample={t(`signUp.consent.${role}`)} />
        </View>
      </View>
      {legalKindsFor(role).map((kind) => (
        <View key={kind} className="min-h-12 justify-center py-3 pl-12">
          <TextSkeleton type="callout" sample={t(LEGAL_LABEL_KEYS[kind])} />
        </View>
      ))}
    </View>
  );
}
