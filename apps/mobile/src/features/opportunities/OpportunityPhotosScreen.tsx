import { useQuery } from "@tanstack/react-query";
import { router, useLocalSearchParams } from "expo-router";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

// Deep paths, not the jobs barrel: the job screen imports this feature.
import { PhotoPages, startPage } from "@/features/jobs/PhotoPages";
import { useOpportunityDenied } from "@/features/pro-home/useOpportunities";

import { opportunityQueryOptions, useRefreshExpiredMedia } from "./useOpportunity";

/**
 * The request's photos full screen, for the pro (`/opportunities/[id]/photos?index=…`, over the
 * request): one photo per page, whole on the navy page, swiped through, with a round close and
 * "2 of 3" at the top, as the job's photos open for the customer. Videos stay tiles on the
 * request (no player yet). It reads the request the screen under it already holds (never fetched
 * here; a link without it on screen closes again) and asks for it again when a photo's signed URL
 * expires. Once the request is denied to this pro (its detail answered 404, on any screen), it
 * shows no photo, asks for nothing more and closes: removing the cached request alone would not
 * tell this screen, which keeps what it last read.
 */
export function OpportunityPhotosScreen() {
  const { t } = useTranslation();
  const { id, index } = useLocalSearchParams<{ id: string; index?: string }>();
  const { data, dataUpdatedAt, refetch } = useQuery({
    ...opportunityQueryOptions(id),
    enabled: false,
  });
  const denied = useOpportunityDenied(id);
  const photos = useMemo(
    () => (denied ? [] : (data?.media.filter((item) => item.kind === "photo") ?? [])),
    [data, denied],
  );
  const [start] = useState(() => startPage(index, photos.length));
  const now = useRefreshExpiredMedia(photos, dataUpdatedAt, refetch);

  const empty = photos.length === 0;
  useEffect(() => {
    if (empty) router.back();
  }, [empty]);
  if (empty) return null;

  return (
    <PhotoPages
      photos={photos}
      start={start}
      now={now}
      pageLabel={(number, total) => t("opportunities.media.photo", { number, total })}
      countLabel={(number, total) => t("opportunities.media.page", { number, total })}
      closeLabel={t("opportunities.media.close")}
      testID="opportunity-photos"
    />
  );
}
