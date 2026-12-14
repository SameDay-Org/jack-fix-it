import { useTranslation } from "react-i18next";
import { Text, View } from "react-native";

import { Chip } from "@/components/ui";
import { appVariant } from "@/features/jobs/config";

import { picksCallingCode } from "./config";
import { CALLING_CODES, type CallingCode } from "./phoneNumber";

type CallingCodePickerProps = {
  value: CallingCode;
  onChange: (code: CallingCode) => void;
  /** While a code is being sent: the number it goes to stays as it is. */
  disabled?: boolean;
  testID?: string;
};

/** Each calling code's catalog key under `phone.callingCodes`, which names it with its country. */
const COUNTRY = { "+1": "us", "+55": "br" } as const satisfies Record<CallingCode, string>;

/**
 * The calling code above the phone field: a label like the field's own, then one radio chip per
 * code the app can format (`US +1`, `Brazil +55`), the picked one filled. The production build
 * offers only +1, so there it draws nothing and the number field's `+1` prefix says it.
 */
export function CallingCodePicker({ value, onChange, disabled, testID }: CallingCodePickerProps) {
  const { t } = useTranslation();
  const label = t("phone.countryCode");

  if (!picksCallingCode(appVariant)) return null;

  return (
    <View>
      <Text className="mb-2 text-callout font-semibold text-navy-900">{label}</Text>
      <View
        accessibilityRole="radiogroup"
        accessibilityLabel={label}
        className="flex-row flex-wrap gap-2"
        testID={testID}
      >
        {CALLING_CODES.map((code) => (
          <Chip
            key={code}
            label={t(`phone.callingCodes.${COUNTRY[code]}`)}
            selected={code === value}
            selectionRole="radio"
            disabled={disabled}
            onPress={() => onChange(code)}
            testID={testID && `${testID}-${COUNTRY[code]}`}
          />
        ))}
      </View>
    </View>
  );
}
