import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { ScrollView, Text, View } from "react-native";
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withTiming,
} from "react-native-reanimated";

import { ACCOUNT_GLYPHS } from "@/components/icons";
import { ICON_TILE, ICON_TILE_TINT, IconTile } from "@/components/ui";
import { tokens } from "@/theme";

const TILE = ICON_TILE.lg;
// One slow breath out of the tile, and how far it grows (within the box around it).
const BREATH_MS = 2400;
const HALO_GROWTH = 0.4;

/**
 * A conversation the team has not joined yet, in place of its thread (#741): who the pro waits
 * for, when they can write, and that leaving loses nothing. It promises no time and no
 * notification. `offline`: the last look got no answer, so what is shown may be behind.
 */
export function WaitingRoom({ offline }: { offline: boolean }) {
  const { t } = useTranslation();
  return (
    // Scrolls at the largest text sizes rather than clipping.
    <ScrollView
      className="flex-1"
      contentContainerClassName="flex-grow items-center justify-center gap-3 px-8 py-6"
      testID="support-chat-waiting"
    >
      <WaitingMark />
      <Text accessibilityRole="header" className="text-center text-title-2 text-navy-900">
        {t("supportChat.status.requested")}
      </Text>
      <Text className="text-center text-callout text-gray-500">{t("supportChat.waiting")}</Text>
      <Text className="text-center text-callout text-gray-500">
        {t("supportChat.thread.waiting.leave")}
      </Text>
      {offline ? (
        <Text
          accessibilityLiveRegion="polite"
          className="text-center text-footnote text-danger"
          testID="support-chat-waiting-offline"
        >
          {t("supportChat.thread.waiting.offline")}
        </Text>
      ) : null}
    </ScrollView>
  );
}

/** The live chat mark with a soft halo breathing out of it; the mark alone under Reduce Motion. */
function WaitingMark() {
  const reduceMotion = useReducedMotion();
  const breath = useSharedValue(0);

  useEffect(() => {
    if (reduceMotion) return;
    breath.value = withRepeat(
      withTiming(1, { duration: BREATH_MS, easing: Easing.out(Easing.quad) }),
      -1,
    );
    return () => {
      cancelAnimation(breath);
      breath.value = 0;
    };
  }, [breath, reduceMotion]);

  const halo = useAnimatedStyle(() => ({
    opacity: 1 - breath.value,
    transform: [{ scale: 1 + HALO_GROWTH * breath.value }],
  }));

  return (
    <View
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      className="mb-5 items-center justify-center"
    >
      {reduceMotion ? null : (
        <Animated.View
          className="absolute"
          style={[
            {
              width: TILE.side,
              height: TILE.side,
              borderRadius: tokens.radius[TILE.radius],
              backgroundColor: ICON_TILE_TINT,
            },
            halo,
          ]}
        />
      )}
      <IconTile slug="live-chat" glyph={ACCOUNT_GLYPHS.liveChat} size="lg" />
    </View>
  );
}
