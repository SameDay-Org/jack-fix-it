import type { ParseKeys } from "i18next";
import { useTranslation } from "react-i18next";
import { Pressable, Text, View } from "react-native";

import { ControlIcon } from "@/components/icons";
import { useFlag } from "@/components/ui";
import { cx } from "@/components/ui/cx";
import {
  LEGAL_LABEL_KEYS,
  legalKindsFor,
  useOpenLegalPage,
  type LegalKind,
} from "@/features/legal";
import { tokens } from "@/theme";

import type { SignUpRole } from "../roles";

/** The consent line of each role: a pro also agrees to the Pro Agreement. */
const CONSENT_LINE = {
  customer: "signUp.consent.customer",
  pro: "signUp.consent.pro",
} as const satisfies Record<SignUpRole, ParseKeys>;

/** The chevron of a document's row, as on a list row. */
const CHEVRON = 20;

type ConsentCheckProps = {
  role: SignUpRole;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  testID?: string;
};

/**
 * The sign-up's consent: an unchecked box and the line it agrees to, then one row per document
 * the line names, opening its published page (in the in-app browser). The box and the line are
 * one checkbox, named by the line; each row is a link of its own, at least 48 dp tall, below it.
 * The box is a circle: the smallest radius token is half its side.
 */
export function ConsentCheck({ role, checked, onChange, disabled, testID }: ConsentCheckProps) {
  const { t } = useTranslation();
  // One hook for every row: one page opens at a time, whichever row is pressed.
  const open = useOpenLegalPage();
  const line = t(CONSENT_LINE[role]);

  return (
    <View>
      <Pressable
        accessibilityRole="checkbox"
        accessibilityLabel={line}
        accessibilityState={{ checked, disabled: disabled ?? false }}
        disabled={disabled}
        onPress={() => onChange(!checked)}
        className="min-h-12 flex-row items-start"
        testID={testID}
      >
        <View className="h-12 w-12 justify-center">
          <View
            className={cx(
              "h-6 w-6 items-center justify-center rounded-sm border-2",
              checked ? "border-green-700 bg-green-700" : "border-navy-900 bg-white",
            )}
          >
            {checked ? <ControlIcon name="check" size={20} color={tokens.colors.white} /> : null}
          </View>
        </View>
        <Text className="flex-1 py-3 text-callout text-navy-900">{line}</Text>
      </Pressable>
      {legalKindsFor(role).map((kind) => (
        <DocumentRow
          key={kind}
          kind={kind}
          onPress={() => void open(kind)}
          testID={testID ? `${testID}-${kind}` : undefined}
        />
      ))}
    </View>
  );
}

/** A document under the consent line: its name and a chevron, the whole width a link. */
function DocumentRow({
  kind,
  onPress,
  testID,
}: {
  kind: LegalKind;
  onPress: () => void;
  testID?: string;
}) {
  const { t } = useTranslation();
  const [pressed, pressIn, pressOut] = useFlag();
  const name = t(LEGAL_LABEL_KEYS[kind]);
  return (
    <Pressable
      accessibilityRole="link"
      accessibilityLabel={name}
      accessibilityHint={t("legal.opensInBrowser")}
      onPress={onPress}
      onPressIn={pressIn}
      onPressOut={pressOut}
      // The name lines up with the consent line, past the box's column.
      className={cx(
        "min-h-12 flex-row items-center gap-3 rounded-md pl-12",
        pressed && "bg-navy-900/5",
      )}
      testID={testID}
    >
      <Text className="flex-1 py-3 text-callout font-semibold text-navy-900">{name}</Text>
      <ControlIcon name="chevron" size={CHEVRON} color={tokens.colors["gray-500"]} />
    </Pressable>
  );
}
