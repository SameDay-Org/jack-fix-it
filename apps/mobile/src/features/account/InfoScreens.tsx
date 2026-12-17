import { useTranslation } from "react-i18next";
import { ScrollView, Text } from "react-native";

import { useSession } from "@/api";
import { ListGroup, ListRow, Screen } from "@/components/ui";
import { BackButton } from "@/features/auth/components/BackButton";
import { LEGAL_LABEL_KEYS, legalKindsFor, useOpenLegalPage } from "@/features/legal";

/*
 * Legal (#293, #599): the documents the account accepts, each opening its published page on the
 * site in the in-app browser. The site is the only source of the texts and their versions.
 * Help is `help/HelpScreen`.
 */

/** Legal: a document's page, left-aligned like the texts it lists. */
export function LegalScreen() {
  const { t } = useTranslation();
  const role = useSession().user?.role;
  const open = useOpenLegalPage();
  return (
    <Screen bar="light" testID="legal-screen">
      <ScrollView contentContainerClassName="gap-4 px-4 pb-6 pt-2">
        <BackButton fallbackHref="/account" />
        <Text accessibilityRole="header" className="text-title-1 text-navy-900">
          {t("legal.title")}
        </Text>
        <Text className="text-body text-navy-900">{t("legal.lead")}</Text>
        <ListGroup testID="legal-documents">
          {legalKindsFor(role).map((kind) => (
            <ListRow
              key={kind}
              label={t(LEGAL_LABEL_KEYS[kind])}
              accessibilityHint={t("legal.opensInBrowser")}
              onPress={() => void open(kind)}
              testID={`legal-${kind}`}
            />
          ))}
        </ListGroup>
      </ScrollView>
    </Screen>
  );
}
