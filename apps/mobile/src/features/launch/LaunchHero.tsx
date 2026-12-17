import type { ReactNode } from "react";
import { View } from "react-native";

import { useSession } from "@/api";
import { Screen } from "@/components/ui";
import { WelcomeActions } from "@/features/auth/components/WelcomeActions";

import { BrandHero } from "./BrandHero";

type LaunchHeroProps = {
  /** The rolling word's element: a `WordRotator`, or a plain green word for the static frame. */
  word: ReactNode;
  /** Called once, when the hero's headline rows are laid out natively. */
  onLaidOut?: () => void;
  testID?: string;
};

const noop = () => undefined;

/**
 * The launch frame: Welcome's own composition, full-bleed navy with the brand hero above the
 * actions bubble, except that the bubble is invisible and the hero's word rolls. The bubble still
 * takes its space, so the sentence sits exactly where Welcome's does and the exit fades one
 * headline into the same headline.
 */
export function LaunchHero({ word, onLaidOut, testID }: LaunchHeroProps) {
  const { cleanupPending } = useSession();

  return (
    <Screen bar="hero" edges={[]} testID={testID}>
      <View className="flex-1 bg-navy-900">
        <BrandHero word={word} onLaidOut={onLaidOut} testID={testID && `${testID}-headline`} />
        <WelcomeActions
          hidden
          cleanupPending={cleanupPending}
          onGetStarted={noop}
          onLogin={noop}
          testID={testID && `${testID}-actions`}
        />
      </View>
    </Screen>
  );
}
