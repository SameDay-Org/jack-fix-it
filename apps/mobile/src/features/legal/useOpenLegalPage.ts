import { openBrowserAsync } from "expo-web-browser";
import { useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";

import { showToast } from "@/components/ui";
import { activeLanguage } from "@/i18n";

import { legalPageUrl, type LegalKind } from "./documents";

/**
 * Returns `open(kind)`: the document's published page in the in-app browser (a Safari view on
 * iOS, a Custom Tab on Android), in the language on screen at the press. One page at a time:
 * Android throws when an open starts before the last one has finished, so a press meanwhile opens
 * nothing (on iOS the call lasts until the person closes the page). A browser that does not open
 * shows a toast; its error is neither shown nor logged. `open` never rejects.
 */
export function useOpenLegalPage(): (kind: LegalKind) => Promise<void> {
  const { t } = useTranslation();
  const opening = useRef(false);

  return useCallback(
    async (kind: LegalKind) => {
      if (opening.current) return;
      opening.current = true;
      try {
        await openBrowserAsync(legalPageUrl(kind, activeLanguage()));
      } catch {
        showToast({ message: t("legal.openFailed"), tone: "danger" });
      } finally {
        opening.current = false;
      }
    },
    [t],
  );
}
