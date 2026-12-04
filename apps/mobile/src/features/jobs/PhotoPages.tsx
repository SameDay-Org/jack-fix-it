import { router } from "expo-router";
import { useState } from "react";
import {
  ScrollView,
  Text,
  useWindowDimensions,
  View,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from "react-native";

import { Button, Screen } from "@/components/ui";

import { PhotoImage, type ShownPhoto } from "./AfterPhotos";

// The close button and the count sit this far below the status bar (the page starts under it).
const BAR_TOP = 8;

/** The page a link asks for (`?index=`), kept inside the photos there are. */
export function startPage(raw: string | undefined, total: number): number {
  const page = raw !== undefined && /^\d+$/.test(raw) ? Number(raw) : 0;
  return Math.min(Math.max(0, page), Math.max(0, total - 1));
}

type PhotoPagesProps = {
  photos: readonly ShownPhoto[];
  /** The page shown first. */
  start: number;
  /** The time the photos are drawn at: an expired URL shows the frame, never a broken image. */
  now: number;
  /** A page's name for screen readers, from its 1-based number: "Photo 2 of 3". */
  pageLabel: (number: number, total: number) => string;
  /** The count over the corner, from the page's 1-based number: "2 of 3". */
  countLabel: (number: number, total: number) => string;
  closeLabel: string;
  testID: string;
};

/**
 * Photos full screen, over the screen that opened them: one photo per page, whole on the navy
 * page, swiped through, with a round close and "2 of 3" at the top. Each page is an image named
 * for screen readers. The caller holds the photos and keeps their URLs fresh.
 */
export function PhotoPages({
  photos,
  start,
  now,
  pageLabel,
  countLabel,
  closeLabel,
  testID,
}: PhotoPagesProps) {
  const { width } = useWindowDimensions();
  const [page, setPage] = useState(start);

  const onScrollEnd = (event: NativeSyntheticEvent<NativeScrollEvent>) => {
    const next = Math.round(event.nativeEvent.contentOffset.x / width);
    setPage(Math.min(photos.length - 1, Math.max(0, next)));
  };

  return (
    <Screen bar="hero" edges={["bottom"]} testID={`${testID}-screen`}>
      <ScrollView
        horizontal
        pagingEnabled
        showsHorizontalScrollIndicator={false}
        contentOffset={{ x: start * width, y: 0 }}
        onMomentumScrollEnd={onScrollEnd}
        testID={`${testID}-pages`}
      >
        {photos.map((photo, number) => (
          <View
            key={photo.url}
            accessible
            accessibilityRole="image"
            accessibilityLabel={pageLabel(number + 1, photos.length)}
            className="flex-1"
            style={{ width }}
            testID={`${testID}-page-${number}`}
          >
            <PhotoImage
              photo={photo}
              now={now}
              fit="contain"
              tone="dark"
              testID={`${testID}-page-${number}`}
            />
          </View>
        ))}
      </ScrollView>
      <View
        className="absolute left-4 right-4 flex-row items-center justify-between"
        style={{ top: BAR_TOP }}
      >
        <Button
          glyph="close"
          variant="hero"
          label={closeLabel}
          onPress={() => router.back()}
          testID={`${testID}-close`}
        />
        {photos.length > 1 ? (
          <Text
            accessibilityElementsHidden
            importantForAccessibility="no"
            className="text-callout font-semibold text-white"
            testID={`${testID}-count`}
          >
            {countLabel(page + 1, photos.length)}
          </Text>
        ) : null}
      </View>
    </Screen>
  );
}
