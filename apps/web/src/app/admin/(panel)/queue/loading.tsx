import { BADGE } from "@/components/panel/badge";
import { BUTTON_BOX } from "@/components/panel/button";
import { ROW_DENSITY } from "@/components/panel/list-row";
import { PageHeader } from "@/components/panel/page-header";
import {
  Skeleton,
  SkeletonControl,
  SkeletonLine,
  SkeletonWords,
} from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";
import { cn } from "@/lib/utils";

import {
  BAR,
  BAR_PHONE,
  FACT,
  FACT_AGE,
  FACT_STATUS,
  FACTS,
  FIELD,
  FIELD_ACTIONS,
  FIELD_LABEL,
  FIELD_WIDE,
  FIELD_ZIP,
  FIELDS,
  HEAD,
  LIST,
  ROW,
  ROWS,
  TAB,
  WORK,
} from "./frame";
import { QUEUE_TABS } from "./queue";

const SHOWN = 6;
/** The filters in the page's order, each with the box the page gives it. */
const FILTERS = [
  ["search", FIELD_WIDE],
  ["status", FIELD],
  ["category", FIELD],
  ["zip", FIELD_ZIP],
  ["assigned", FIELD],
] as const;
/** A `ListRow`'s own box (`components/panel/list-row.tsx`), as `SkeletonRow` repeats it. */
const LIST_ROW = "flex items-center gap-3 border-b border-panel-line px-4 last:border-b-0";

/**
 * The queue's frame while the API answers, in the page's own layout (`frame.ts`): its heading
 * and sentence, the nine tabs (each block holds its tab's words and the room of a count, so the
 * row wraps where the real one will), the filters as the width shows them (one button on a
 * phone, the fields on one line from 1024 px), then the list as the page draws it: the header
 * and rows of the table from 1024 px, a card per request under that. Which tab is open, the
 * counts and what each request says are only known when they arrive.
 */
export default async function QueueLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div aria-busy="true" className="flex max-w-6xl flex-col gap-6">
      <PageHeader title={t("admin.queue.title")} description={t("admin.queue.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.queue.loading")}
      </p>
      <div aria-hidden data-part="tabs" className="flex flex-wrap gap-2">
        {QUEUE_TABS.map((tab) => (
          <SkeletonControl key={tab} className={cn(TAB, "border-transparent")}>
            {t(`admin.queue.tabs.${tab}`)}
            {/* A count's room: one figure for a bucket, three for all of them, none for "mine". */}
            {tab === "mine" ? null : (
              <span className="ml-2 font-normal tabular-nums">{tab === "all" ? "000" : "0"}</span>
            )}
          </SkeletonControl>
        ))}
      </div>
      <div data-part="work" className={WORK}>
        <div aria-hidden data-part="bar" className={BAR}>
          <div data-part="bar-phone" className={BAR_PHONE}>
            <SkeletonControl className={cn(BUTTON_BOX, "border-transparent")}>
              {/* The icon and its gap. */}
              <span className="inline-block w-6" />
              {t("admin.queue.filters.toggle")}
            </SkeletonControl>
          </div>
          <div className="max-lg:hidden">
            <div data-part="fields" className={FIELDS}>
              {FILTERS.map(([name, box]) => (
                <div key={name} className={box}>
                  <SkeletonWords className={FIELD_LABEL}>
                    {t(`admin.queue.filters.${name}`)}
                  </SkeletonWords>
                  <Skeleton className="h-12 w-full rounded-sm lg:h-10" />
                </div>
              ))}
              <div className={FIELD_ACTIONS}>
                <SkeletonControl className={cn(BUTTON_BOX, "border-transparent")}>
                  {t("admin.queue.filters.apply")}
                </SkeletonControl>
              </div>
            </div>
          </div>
        </div>
        <div data-part="list" className={LIST}>
          <div aria-hidden data-part="head" className={HEAD}>
            <span className="min-w-0 flex-1">
              <SkeletonWords>{t("admin.queue.columns.request")}</SkeletonWords>
            </span>
            <div className={FACTS}>
              <SkeletonWords>{t("admin.queue.columns.status")}</SkeletonWords>
              <SkeletonWords>{t("admin.queue.columns.firstContact")}</SkeletonWords>
              <SkeletonWords className="lg:ml-auto">{t("admin.queue.columns.age")}</SkeletonWords>
              <SkeletonWords>{t("admin.queue.columns.agent")}</SkeletonWords>
            </div>
          </div>
          <ul aria-hidden className={ROWS}>
            {Array.from({ length: SHOWN }, (_, row) => (
              <li key={row} className={cn(LIST_ROW, ROW_DENSITY.comfortable, ROW)}>
                <div className="flex min-w-0 flex-1 flex-col">
                  <SkeletonLine className="w-40" />
                  <SkeletonLine size="xs" className="w-32" />
                </div>
                <div className="shrink-0">
                  <div data-part="facts" className={FACTS}>
                    {/* Each fact holds the commonest words it will say, unseen, so it sits on
                        its line as the real one does: a status, a running timer, an age,
                        nobody yet. */}
                    <div className={FACT_STATUS}>
                      <SkeletonControl className={BADGE}>
                        {t("admin.queue.status.received")}
                      </SkeletonControl>
                    </div>
                    <div className={FACT}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.queue.columns.firstContact")}
                      </SkeletonWords>
                      <SkeletonControl className={cn(BADGE, "whitespace-nowrap tabular-nums")}>
                        {t("admin.queue.timer.left", { time: "0:00" })}
                      </SkeletonControl>
                    </div>
                    <div className={cn(FACT, FACT_AGE)}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.queue.columns.age")}
                      </SkeletonWords>
                      <SkeletonWords className="tabular-nums lg:ml-auto">
                        {t("admin.queue.age.minutes", { count: 0 })}
                      </SkeletonWords>
                    </div>
                    <div className={FACT}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.queue.columns.agent")}
                      </SkeletonWords>
                      <SkeletonWords>{t("admin.queue.unassigned")}</SkeletonWords>
                    </div>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}
