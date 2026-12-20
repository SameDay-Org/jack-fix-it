import { ArrowLeft } from "lucide-react";
import Link from "next/link";

import { Skeleton, SkeletonCard, SkeletonLine, SkeletonWords } from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

import { DISPUTES_PATH } from "../disputes";

/** The summary's facts, as the page names them. */
const FACTS = ["reason", "opened", "job", "customer", "pro"] as const;
/** The two sides of a dispute, under the page's own names: what was reported, what was answered. */
const SIDES = ["customerReport", "proReply"] as const;
/** A request's code, for its width alone: the title names the dispute by it. */
const CODE = "JF-000000";

/**
 * The dispute's frame while the API answers, in the page's own layout: the way back to the
 * list (the real link: it works while the rest loads), the summary with its title, its status
 * and its five facts under the page's own names (the second holds a time and an age, which
 * wrap on a phone as the page's do), the two sides, then the photos, the money and the history.
 * From the two sides down, a card is as tall as what the dispute holds (two lines a side here),
 * which only the data says.
 */
export default async function DisputeLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div className="flex max-w-5xl flex-col gap-6" aria-busy="true">
      <Link
        href={DISPUTES_PATH}
        className="inline-flex items-center gap-2 self-start rounded-pill text-sm font-semibold text-panel-ink outline-none hover:underline focus-visible:ring-2 focus-visible:ring-panel-brand-ink focus-visible:ring-offset-2"
      >
        <ArrowLeft aria-hidden className="size-4" />
        {t("admin.disputes.detail.back")}
      </Link>
      <p role="status" className="sr-only">
        {t("admin.disputes.detail.loading")}
      </p>
      <div
        aria-hidden
        data-skeleton="card"
        data-part="summary"
        className="flex flex-col gap-6 rounded-md bg-panel-raised p-6 ring-1 ring-panel-line ring-inset"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <SkeletonWords className="text-2xl font-bold">
            {t("admin.disputes.detail.title", { code: CODE })}
          </SkeletonWords>
          <Skeleton className="h-6 w-14 rounded-pill" />
        </div>
        <div className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-3 text-sm">
          {FACTS.map((fact) => (
            <div key={fact} className="contents">
              <SkeletonWords>{t(`admin.disputes.detail.${fact}`)}</SkeletonWords>
              {fact === "opened" ? (
                <div className="flex flex-wrap items-center gap-2">
                  <SkeletonLine className="w-48" />
                  <Skeleton className="h-6 w-44 rounded-pill" />
                </div>
              ) : (
                <SkeletonLine className="w-28" />
              )}
            </div>
          ))}
        </div>
      </div>
      <div className="grid gap-6 lg:grid-cols-2">
        {SIDES.map((side) => (
          <div
            key={side}
            aria-hidden
            data-skeleton="card"
            className="flex flex-col gap-3 rounded-md bg-panel-raised p-6 ring-1 ring-panel-line ring-inset"
          >
            <SkeletonWords className="text-sm font-semibold">
              {t(`admin.disputes.detail.${side}`)}
            </SkeletonWords>
            <div className="flex flex-col">
              <SkeletonLine size="base" />
              <SkeletonLine size="base" className="w-3/5" />
              {/* The pro's reply says when it was written. */}
              {side === "proReply" ? (
                <div className="mt-3">
                  <SkeletonLine size="xs" className="w-40" />
                </div>
              ) : null}
            </div>
          </div>
        ))}
      </div>
      <SkeletonCard lines={3} className="h-80" />
      <SkeletonCard lines={5} className="h-76" />
      <SkeletonCard lines={4} className="h-64" />
    </div>
  );
}
