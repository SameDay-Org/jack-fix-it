import { useState, type ReactNode } from "react";
import {
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  Text,
  useWindowDimensions,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { tokens } from "@/theme";

import { cx } from "./cx";
import { useLiquidGlass } from "./GlassSurface";

export type SheetContentProps = {
  title?: string;
  children: ReactNode;
  /** Buttons for the actions row, right-aligned, always in view. */
  actions?: ReactNode;
  /**
   * Pair with `sheetOptions("fitToContents")`: the sheet is as tall as this content, so the
   * scaffold sizes itself from the content instead of filling the sheet, and the body is capped
   * at `sheet.fitBodyMaxFraction` of the window so a long body scrolls and the actions stay in
   * view. Android shows only the dimmed backdrop when a fit-to-contents sheet gets a filling
   * (`flex: 1`) root.
   */
  fitToContents?: boolean;
  /**
   * With `fitToContents`, for a short sheet of choices: the body is a plain view, and the whole
   * sheet turns into one scroll view only once the body outgrows the cap (a large font). An iOS
   * form sheet draws a scroll view that sits under a title at the sheet's top-left, over the title
   * (react-native-screens resizes the sheet's scroll view to the whole sheet); as the sheet's only
   * child, the scroll view is where that puts it.
   */
  scrollWhenOverflowing?: boolean;
  /** The white surface even where the system draws Liquid Glass, so the page never shows through. */
  opaque?: boolean;
  testID?: string;
};

/**
 * The body of a form sheet on the 4-pt grid: optional title, a body that scrolls when the detent
 * is shorter than the content, and an actions row that stays in view. It respects the bottom safe
 * area and keeps inputs above the keyboard. Where the system draws Liquid Glass the surface stays
 * transparent; everywhere else it is the white sheet surface (the route's `sheetCornerRadius`
 * rounds it). With fraction detents the scaffold fills the sheet; with `fitToContents` it takes
 * the content's height.
 */
export function SheetContent({
  title,
  children,
  actions,
  fitToContents = false,
  scrollWhenOverflowing = false,
  opaque = false,
  testID,
}: SheetContentProps) {
  const { top, bottom } = useSafeAreaInsets();
  const { height: windowHeight } = useWindowDimensions();
  const glass = useLiquidGlass();
  const [overflowing, setOverflowing] = useState(false);
  const bodyCap = windowHeight * tokens.sheet.fitBodyMaxFraction;
  const bodyStyle = fitToContents ? { maxHeight: bodyCap } : undefined;
  const plain = fitToContents && scrollWhenOverflowing;
  const heading = title ? <Text className="text-title-2 text-navy-900">{title}</Text> : null;
  const actionRow = actions ? (
    <View className="flex-row justify-end gap-2 pt-2">{actions}</View>
  ) : null;

  return (
    // iOS needs the padding; Android resizes the window for the keyboard on its own.
    <KeyboardAvoidingView
      behavior={Platform.OS === "ios" ? "padding" : undefined}
      testID={testID}
      className={cx(fitToContents ? "shrink" : "flex-1", (!glass || opaque) && "bg-white")}
    >
      {plain && overflowing ? (
        // The whole sheet scrolls, as tall as the screen allows; the bottom inset is in the scroll.
        <ScrollView
          className="shrink"
          style={{ maxHeight: windowHeight - top }}
          contentContainerStyle={{ paddingBottom: bottom }}
          keyboardShouldPersistTaps="handled"
          bounces={false}
          testID={testID && `${testID}-scroll`}
        >
          <View className="gap-4 px-4 pb-4 pt-6">
            {heading}
            <View className="gap-3">{children}</View>
            {actionRow}
          </View>
        </ScrollView>
      ) : (
        <View
          className="shrink"
          style={{ paddingBottom: bottom }}
          testID={testID && `${testID}-inset`}
        >
          <View className="shrink gap-4 px-4 pb-4 pt-6">
            {heading}
            {plain ? (
              <View
                className="gap-3"
                onLayout={(event) => {
                  if (event.nativeEvent.layout.height > bodyCap) setOverflowing(true);
                }}
                testID={testID && `${testID}-body`}
              >
                {children}
              </View>
            ) : (
              <ScrollView
                className="shrink"
                style={bodyStyle}
                contentContainerClassName="gap-3"
                keyboardShouldPersistTaps="handled"
                bounces={false}
              >
                {children}
              </ScrollView>
            )}
            {actionRow}
          </View>
        </View>
      )}
    </KeyboardAvoidingView>
  );
}
