import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Linking, Pressable, ScrollView, Text, View } from "react-native";

import { Screen, showToast } from "@/components/ui";
import { BackButton } from "@/features/auth/components/BackButton";
import { languageOf, type Language } from "@/i18n";

import { LEGAL_DOCUMENT_IDS, legalText, publicLegalUrl, type LegalDocumentId } from "./documents";
import { parseLegalText, type LegalBlock, type LegalRun } from "./parse";

/**
 * Legal: the Terms, the Privacy Policy and the Pro Agreement, in the app's language (EN or ES).
 * Each has a link to its public page at the top; the texts follow. The texts are the
 * version-locked documents in `texts/`.
 */
export function LegalScreen() {
  const { t, i18n } = useTranslation();
  const language: Language = languageOf(i18n.resolvedLanguage) ?? "en";
  return (
    <Screen bar="light" testID="legal-screen">
      <ScrollView contentContainerClassName="gap-6 px-4 pb-6 pt-2">
        <BackButton fallbackHref="/account" />
        <Text accessibilityRole="header" className="text-title-1 text-navy-900">
          {t("legal.title")}
        </Text>
        <View className="gap-2" testID="legal-links">
          {LEGAL_DOCUMENT_IDS.map((id) => (
            <LegalWebLink key={id} id={id} language={language} />
          ))}
        </View>
        {LEGAL_DOCUMENT_IDS.map((id) => (
          <LegalDocumentText key={id} id={id} language={language} />
        ))}
      </ScrollView>
    </Screen>
  );
}

/** A document's text, as its blocks; memoized per language. */
function LegalDocumentText({ id, language }: { id: LegalDocumentId; language: Language }) {
  const blocks = useMemo(() => parseLegalText(legalText(id, language)), [id, language]);
  return (
    <View className="gap-4" testID={`legal-${id}`}>
      {blocks.map((block, index) => (
        <LegalBlockView key={index} block={block} />
      ))}
    </View>
  );
}

function LegalWebLink({ id, language }: { id: LegalDocumentId; language: Language }) {
  const { t } = useTranslation();
  const name = t(`legal.documents.${id}`);
  const openWeb = () =>
    Linking.openURL(publicLegalUrl(id, language)).catch(() =>
      showToast({ message: t("legal.openFailed"), tone: "danger" }),
    );
  return (
    <Pressable
      accessibilityRole="link"
      accessibilityLabel={`${name}: ${t("legal.viewOnWeb")}`}
      onPress={openWeb}
      className="min-h-12 justify-center"
      testID={`legal-${id}-web`}
    >
      <Text className="text-callout font-semibold text-navy-900 underline">{name}</Text>
      <Text className="text-callout text-gray-500">{t("legal.viewOnWeb")}</Text>
    </Pressable>
  );
}

function LegalBlockView({ block }: { block: LegalBlock }) {
  switch (block.kind) {
    case "rule":
      return <View className="h-px bg-navy-900 opacity-10" />;
    case "title":
      return (
        <Text accessibilityRole="header" className="text-title-1 text-navy-900">
          {runs(block.runs)}
        </Text>
      );
    case "heading":
      return (
        <Text accessibilityRole="header" className="text-headline text-navy-900">
          {runs(block.runs)}
        </Text>
      );
    case "item":
      return (
        <View className="flex-row gap-2 pl-2">
          <Text className="text-body text-navy-900">•</Text>
          <Text className="shrink text-body text-navy-900">{runs(block.runs)}</Text>
        </View>
      );
    case "paragraph":
      return <Text className="text-body text-navy-900">{runs(block.runs)}</Text>;
  }
}

function runs(parts: LegalRun[]) {
  return parts.map((part, index) =>
    part.bold ? (
      <Text key={index} className="font-semibold">
        {part.text}
      </Text>
    ) : (
      part.text
    ),
  );
}
