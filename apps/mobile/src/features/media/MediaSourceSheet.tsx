import { useTranslation } from "react-i18next";
import { Text } from "react-native";

import { Button, SheetContent } from "@/components/ui";

import { useMediaSourceChoice } from "./mediaSource";

/**
 * The "Camera or library" choice, rendered by a sheet route presented with
 * `sheetOptions("fitToContents")`. The choices are full-width buttons in the body, so they never
 * squeeze into one row on a narrow phone or at a large font, and their labels wrap rather than
 * being cut there (#441). Choosing answers the waiting `chooseMediaSource`; the camera or picker
 * opens over this sheet, and the caller closes it after. Cancel, at the bottom, closes the sheet
 * with no choice. The surface is opaque white, so the page under the sheet never shows through,
 * and the body scrolls only at a font too large for it (an iOS form sheet drew a scrolling body
 * over the title).
 */
export function MediaSourceSheet() {
  const { t } = useTranslation();
  const { acceptsVideo, choose, cancel } = useMediaSourceChoice();

  return (
    <SheetContent
      title={t(acceptsVideo ? "media.source.titleMedia" : "media.source.title")}
      fitToContents
      scrollWhenOverflowing
      opaque
      testID="media-source-sheet"
    >
      <Text className="text-callout text-gray-500">
        {t(acceptsVideo ? "media.source.bodyMedia" : "media.source.body")}
      </Text>
      <Button
        label={t("media.source.library")}
        size="lg"
        wrap
        onPress={() => choose("library")}
        testID="media-source-library"
      />
      <Button
        label={t("media.source.camera")}
        size="lg"
        variant="secondary"
        wrap
        onPress={() => choose("camera")}
        testID="media-source-camera"
      />
      <Button
        label={t("media.source.cancel")}
        size="lg"
        variant="ghost"
        wrap
        onPress={cancel}
        testID="media-source-cancel"
      />
    </SheetContent>
  );
}
