import {
  Skeleton,
  SkeletonControl,
  SkeletonLine,
  SkeletonWords,
} from "@/components/panel/skeleton";
import { PageHeader } from "@/components/panel/page-header";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

import { FOLLOWUP_VIEWS } from "./followups";

const ROWS = 5;
/** The box of a view's tab and of the "Show" button: their own classes, without the colors. */
const PILL = "inline-flex h-9 items-center rounded-pill px-4 text-sm font-semibold";

/**
 * The follow-ups' frame while the API answers, in the page's own layout: its heading and
 * sentence, the views (each block holds its tab's words, so it is as wide as the tab and the
 * row wraps as the page's will), an admin's "whose" control, then rows in the shape of a
 * follow-up due today: stacked on a phone, four columns from 1024 px, where the time and its
 * mark take two lines of the third. How long a note is, only the data says: a longer one makes
 * its row taller when it arrives.
 */
export default async function FollowupsLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div className="flex flex-col gap-6" aria-busy="true">
      <PageHeader title={t("admin.followups.title")} description={t("admin.followups.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.followups.loading")}
      </p>
      <div
        aria-hidden
        data-part="control"
        className="flex flex-wrap items-center justify-between gap-3"
      >
        <div className="flex flex-wrap gap-2">
          {FOLLOWUP_VIEWS.map((due) => (
            <SkeletonControl key={due} className={PILL}>
              {t(`admin.followups.views.${due}`)}
            </SkeletonControl>
          ))}
        </div>
        {/* Only an admin chooses whose follow-ups to see. */}
        {user.role === "admin" ? (
          <div className="flex flex-wrap items-center gap-2">
            <SkeletonWords className="text-sm font-semibold">
              {t("admin.followups.assignee.label")}
            </SkeletonWords>
            <Skeleton className="h-9 w-28 rounded-pill" />
            <SkeletonControl className={PILL}>{t("admin.followups.assignee.show")}</SkeletonControl>
          </div>
        ) : null}
      </div>
      <ul aria-hidden className="flex flex-col gap-3">
        {Array.from({ length: ROWS }, (_, index) => (
          <li key={index}>
            <div
              data-skeleton="row"
              className="flex flex-col gap-3 rounded-md bg-panel-raised px-4 py-4 ring-1 ring-panel-line ring-inset lg:grid lg:grid-cols-[--spacing(32)_minmax(0,1fr)_--spacing(56)_auto] lg:items-center lg:gap-4"
            >
              <div className="flex flex-col gap-1">
                <SkeletonLine size="base" className="w-24" />
                <SkeletonLine size="xs" className="w-16" />
              </div>
              {/* A note is a sentence: two lines of a phone's width, one of the wide column. */}
              <div className="flex flex-col">
                <SkeletonLine size="base" className="lg:w-3/5" />
                <SkeletonLine size="base" className="w-2/5 lg:hidden" />
              </div>
              <div className="flex flex-col gap-1">
                {/* The time, then its mark ("Today", "Overdue"): side by side on a phone, the
                    mark under the time in its fixed column (56 spacing steps). */}
                <div className="flex flex-wrap items-center gap-2">
                  <SkeletonLine className="w-48" />
                  <Skeleton className="h-5 w-16 rounded-pill" />
                </div>
                <SkeletonLine className="w-20" />
              </div>
              <Skeleton className="h-9 w-24 rounded-pill" />
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
