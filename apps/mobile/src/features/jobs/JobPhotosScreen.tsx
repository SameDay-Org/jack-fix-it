import { useQuery } from "@tanstack/react-query";
import { router, useLocalSearchParams } from "expo-router";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { isCurrentGeneration, useSessionGeneration } from "@/api";
import { useRefreshExpiredMedia } from "@/features/opportunities/useOpportunity";

import { customerJobQueryOptions } from "./api";
import { PhotoPages, startPage } from "./PhotoPages";

const NO_PHOTOS: readonly never[] = [];

/**
 * The job's after photos full screen (`/requests/[id]/photos?index=…`, over the job): one photo
 * per page, whole on the navy page, swiped through, with a round close and "2 of 3" at the top.
 * It reads the job the screen under it already holds (never fetched here; a link without it on
 * screen closes again) and asks for it again when a photo's signed URL expires. Each page is an
 * image named for screen readers.
 */
export function JobPhotosScreen() {
  const { t } = useTranslation();
  const { id, index } = useLocalSearchParams<{ id: string; index?: string }>();
  const generation = useSessionGeneration();
  const {
    data: job,
    dataUpdatedAt,
    refetch,
  } = useQuery({
    ...customerJobQueryOptions(id, generation),
    enabled: false,
  });
  const photos = job?.photos.after ?? NO_PHOTOS;
  const [start] = useState(() => startPage(index, photos.length));
  // `refetch` runs even on a disabled query: only for the session that holds the job.
  const refresh = useCallback(
    () => (isCurrentGeneration(generation) ? refetch() : Promise.resolve()),
    [generation, refetch],
  );
  const now = useRefreshExpiredMedia(photos, dataUpdatedAt, refresh);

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
      pageLabel={(number, total) => t("jobs.afterPhotos.photo", { number, total })}
      countLabel={(number, total) => t("jobs.afterPhotos.page", { number, total })}
      closeLabel={t("jobs.afterPhotos.close")}
      testID="job-photos"
    />
  );
}
