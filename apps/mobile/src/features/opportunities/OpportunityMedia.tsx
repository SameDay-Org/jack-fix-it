import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Image, Pressable, StyleSheet, Text, View } from "react-native";
import Svg, { Circle, Path } from "react-native-svg";

import { FrameGlyph, PHOTO_TILE } from "@/features/media/PhotoTiles";
import { continuousCorners, pressedTransform, tokens } from "@/theme";

import { mediaExpired, type OpportunityMedia as MediaItem } from "./useOpportunity";

export type OpportunityMediaProps = {
  media: readonly MediaItem[];
  /** How many more photos and videos are still being prepared. */
  pending: number;
  /** The time the tiles are drawn at (see `useRefreshExpiredMedia`). */
  now: number;
  /**
   * Opens a photo full screen, by its place among the photos (0-based). With it each photo tile
   * is a button; videos stay tiles (no player yet). Without it no tile is a control.
   */
  onOpenPhoto?: (photoIndex: number) => void;
  testID?: string;
};

const GLYPH_SIZE = 28;

/**
 * The request's photos and videos as a row of tiles. Read as one group ("2 photos, 1 video, 2
 * more being prepared") when no tile is a control; with `onOpenPhoto` the heading says the same,
 * and each photo is a button that opens it full screen, each video an image of its own.
 */
export function OpportunityMedia({
  media,
  pending,
  now,
  onOpenPhoto,
  testID = "opportunity-media",
}: OpportunityMediaProps) {
  const { t } = useTranslation();
  if (media.length === 0 && pending === 0) return null;

  const photos = media.filter((item) => item.kind === "photo").length;
  const videos = media.length - photos;
  const label = [
    photos > 0 ? t("opportunities.media.photos", { count: photos }) : null,
    videos > 0 ? t("opportunities.media.videos", { count: videos }) : null,
    pending > 0 ? t("opportunities.media.pending", { count: pending }) : null,
  ]
    .filter(Boolean)
    .join(", ");

  const title = t("opportunities.media.title");
  const openable = onOpenPhoto !== undefined;
  // Each tile's place among its own kind: "Photo 2 of 3", "Video 1 of 1".
  const placeOf = (index: number) =>
    media.slice(0, index).filter((other) => other.kind === media[index].kind).length;

  return (
    <View className="gap-3" testID={testID}>
      <Text
        accessibilityRole="header"
        accessibilityLabel={openable && label ? `${title}, ${label}` : title}
        className="text-headline text-navy-900"
      >
        {title}
      </Text>
      <View
        accessible={!openable}
        accessibilityLabel={openable ? undefined : label}
        className="gap-2"
      >
        {media.length > 0 ? (
          <View
            accessibilityElementsHidden={!openable}
            importantForAccessibility={openable ? "auto" : "no-hide-descendants"}
            className="flex-row flex-wrap gap-2"
          >
            {media.map((item, index) => {
              const tile = (
                <MediaTile
                  key={item.url}
                  item={item}
                  expired={mediaExpired(item, now)}
                  testID={`${testID}-${index}`}
                />
              );
              if (!onOpenPhoto) return tile;
              const place = placeOf(index);
              if (item.kind !== "photo") {
                return (
                  <View
                    key={item.url}
                    accessible
                    accessibilityRole="image"
                    accessibilityLabel={t("opportunities.media.video", {
                      number: place + 1,
                      total: videos,
                    })}
                  >
                    {tile}
                  </View>
                );
              }
              return (
                <Pressable
                  key={item.url}
                  accessibilityRole="imagebutton"
                  accessibilityLabel={t("opportunities.media.photo", {
                    number: place + 1,
                    total: photos,
                  })}
                  accessibilityHint={t("opportunities.media.openHint")}
                  onPress={() => onOpenPhoto(place)}
                  style={({ pressed }) => (pressed ? pressedTransform : undefined)}
                  testID={`${testID}-${index}-open`}
                >
                  {tile}
                </Pressable>
              );
            })}
          </View>
        ) : null}
        {pending > 0 ? (
          <Text className="text-footnote text-gray-500" testID={`${testID}-pending`}>
            {t("opportunities.media.pending", { count: pending })}
          </Text>
        ) : null}
      </View>
    </View>
  );
}

type MediaTileProps = {
  item: MediaItem;
  expired: boolean;
  testID: string;
};

/**
 * A photo as a thumbnail, a video as a navy tile with a play glyph. An expired or unloadable URL
 * shows a quiet frame instead, never a broken image; the detail refetches fresh URLs.
 */
function MediaTile({ item, expired, testID }: MediaTileProps) {
  const [failed, setFailed] = useState(false);
  const photo = item.kind === "photo" && !expired && !failed;
  const video = item.kind === "video" && !expired;

  return (
    <View
      style={[continuousCorners, PHOTO_TILE]}
      className={`items-center justify-center overflow-hidden rounded-md ${
        video ? "bg-navy-900" : "bg-navy-900/10"
      }`}
      testID={testID}
    >
      {photo ? (
        <Image
          source={{ uri: item.url }}
          style={StyleSheet.absoluteFill}
          resizeMode="cover"
          onError={() => setFailed(true)}
          accessibilityIgnoresInvertColors
          testID={`${testID}-image`}
        />
      ) : null}
      {video ? <PlayGlyph /> : null}
      {!photo && !video ? <FrameGlyph /> : null}
    </View>
  );
}

function PlayGlyph() {
  return (
    <Svg width={GLYPH_SIZE} height={GLYPH_SIZE} viewBox="0 0 24 24" testID="media-play">
      <Circle cx={12} cy={12} r={11} fill={tokens.colors.white} />
      <Path d="M9.5 7.5v9l7.5-4.5z" fill={tokens.colors["navy-900"]} />
    </Svg>
  );
}
