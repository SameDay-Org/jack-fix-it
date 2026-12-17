import type { ParseKeys } from "i18next";
import { Trans, useTranslation } from "react-i18next";
import { Pressable, Text, View } from "react-native";

import { ControlIcon } from "@/components/icons";
import { cx } from "@/components/ui/cx";
import { useOpenLegalPage, type LegalKind } from "@/features/legal";
import { tokens } from "@/theme";

import type { SignUpRole } from "../roles";

/** The consent line of each role: a pro also agrees to the Pro Agreement. */
const CONSENT_LINE = {
  customer: "signUp.consent.customer",
  pro: "signUp.consent.pro",
} as const satisfies Record<SignUpRole, ParseKeys>;

/** The catalog line without its link tags: the checkbox's name for assistive technology. */
const plainText = (line: string) => line.replace(/<\/?[A-Za-z]+>/g, "");

type ConsentCheckProps = {
  role: SignUpRole;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  testID?: string;
};

/**
 * The sign-up's consent: an unchecked box and the line it agrees to, each document in the line a
 * link to its published page (in the in-app browser). The box is a 48 dp checkbox named by the
 * whole line, its mark flush with the fields' edge (a circle: the smallest radius token is half of
 * it); the links stay separate targets, so opening one never checks the box.
 */
export function ConsentCheck({ role, checked, onChange, disabled, testID }: ConsentCheckProps) {
  const { t } = useTranslation();
  const open = useOpenLegalPage();
  const link = (kind: LegalKind) => (
    <Text
      accessibilityRole="link"
      className="font-semibold text-navy-900 underline"
      onPress={() => void open(kind)}
      testID={testID ? `${testID}-${kind}` : undefined}
    />
  );

  return (
    <View className="flex-row items-start">
      <Pressable
        accessibilityRole="checkbox"
        accessibilityLabel={plainText(t(CONSENT_LINE[role]))}
        accessibilityState={{ checked, disabled: disabled ?? false }}
        disabled={disabled}
        onPress={() => onChange(!checked)}
        className="h-12 w-12 justify-center"
        testID={testID}
      >
        <View
          className={cx(
            "h-6 w-6 items-center justify-center rounded-sm border-2",
            checked ? "border-green-700 bg-green-700" : "border-navy-900 bg-white",
          )}
        >
          {checked ? <ControlIcon name="check" size={20} color={tokens.colors.white} /> : null}
        </View>
      </Pressable>
      {/* The offset sits on a view, never on the text: Android finds the link under a finger
          without the text's own padding (a tap landed a line below) and dropped the links'
          underline once the line rendered again. */}
      <View className="flex-1 pt-3">
        <Text className="text-callout text-navy-900">
          <Trans
            i18nKey={CONSENT_LINE[role]}
            components={{
              terms: link("terms"),
              privacy: link("privacy"),
              proAgreement: link("pro_agreement"),
            }}
          />
        </Text>
      </View>
    </View>
  );
}
