import { useTranslation } from "react-i18next";
import { Linking, Pressable, Text, View } from "react-native";

import { showToast } from "@/components/ui";
import { languageOf, type Language } from "@/i18n";

import { publicLegalUrl, type LegalDocumentId } from "./documents";

/**
 * The sign-up's agreement line: the Terms and the Privacy Policy for everyone, and the Pro
 * Agreement for a Pro, each a link to its public page in the app's language.
 */
export function LegalConsent({ pro, testID }: { pro: boolean; testID: string }) {
  const { t, i18n } = useTranslation();
  const language: Language = languageOf(i18n.resolvedLanguage) ?? "en";
  const documents: LegalDocumentId[] = pro
    ? ["terms", "privacy", "proAgreement"]
    : ["terms", "privacy"];
  return (
    <View className="gap-1" testID={testID}>
      <Text className="text-callout text-gray-500">{t("legal.consent.lead")}</Text>
      {documents.map((id) => (
        <Pressable
          key={id}
          accessibilityRole="link"
          onPress={() =>
            Linking.openURL(publicLegalUrl(id, language)).catch(() =>
              showToast({ message: t("legal.openFailed"), tone: "danger" }),
            )
          }
          className="min-h-12 justify-center"
          testID={`${testID}-${id}`}
        >
          <Text className="text-callout font-semibold text-navy-900 underline">
            {t(`legal.documents.${id}`)}
          </Text>
        </Pressable>
      ))}
    </View>
  );
}
