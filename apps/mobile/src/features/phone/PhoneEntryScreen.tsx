import { router } from "expo-router";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { KeyboardAvoidingView, ScrollView, Text, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { useSession } from "@/api";
import { Button, Input, Screen } from "@/components/ui";
import { BackButton } from "@/features/auth/components/BackButton";

import { CallingCodePicker } from "./CallingCodePicker";
import { CODE_LENGTH } from "./config";
import { forgetPendingNumber } from "./phoneFlow";
import { usePhoneEntry } from "./usePhoneEntry";

/**
 * The phone step for an account that has none verified (from Account): the calling code (+1 or
 * +55; the production build offers only +1 and shows no choice), the number behind it, then "Send
 * code". A sign-up verifies its phone inside its own flow (#295).
 */
export function PhoneEntryScreen() {
  // The number typed belongs to the account it was typed for: another account signing in while
  // the step is open starts it empty (#295 Vault B2).
  const userId = useSession().user?.id;
  return <PhoneEntry key={userId} />;
}

function PhoneEntry() {
  const { t } = useTranslation();
  const { top } = useSafeAreaInsets();
  const entry = usePhoneEntry(() => router.push("/verify-phone/code"));

  // Leaving the flow from here (Back, sign-out) forgets any number a code was sent to, even if the
  // code step never opened. The code step forgets it too when it goes.
  useEffect(() => forgetPendingNumber, []);

  return (
    <Screen bar="light" testID="phone-entry-screen">
      <KeyboardAvoidingView
        // Padding on both platforms: the app draws edge to edge on Android, where the window
        // no longer resizes for the keyboard, so the actions would sit under it. It measures
        // itself from the content area, which `Screen` starts below the status bar: the offset
        // adds that back.
        behavior="padding"
        keyboardVerticalOffset={top}
        className="flex-1"
      >
        <ScrollView
          contentContainerClassName="flex-grow gap-6 px-4 pb-4 pt-2"
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag"
        >
          <BackButton />
          <View className="gap-2">
            <Text accessibilityRole="header" className="text-title-1 text-navy-900">
              {t("phone.title")}
            </Text>
            <Text className="text-callout text-gray-500">
              {t("phone.subtitle", { length: CODE_LENGTH })}
            </Text>
          </View>
          <View className="gap-4">
            <CallingCodePicker
              value={entry.countryCode}
              onChange={entry.setCountryCode}
              disabled={entry.sending}
              testID="phone-country"
            />
            <Input
              label={t("phone.numberLabel")}
              prefix={entry.countryCode}
              value={entry.text}
              onChangeText={entry.setText}
              error={entry.error ?? undefined}
              disabled={entry.sending}
              keyboardType="phone-pad"
              inputMode="tel"
              textContentType="telephoneNumber"
              autoComplete="tel"
              importantForAutofill="yes"
              autoFocus
              returnKeyType="send"
              submitBehavior="blurAndSubmit"
              onSubmitEditing={() => void entry.submit()}
              testID="phone-number"
            />
          </View>
          <View className="flex-1" />
          <Button
            label={t("phone.send")}
            size="lg"
            loading={entry.sending}
            onPress={() => void entry.submit()}
            testID="phone-send"
          />
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}
