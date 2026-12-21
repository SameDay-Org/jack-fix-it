import { BADGE } from "@/components/panel/badge";
import { ROW_DENSITY } from "@/components/panel/list-row";
import { PageHeader } from "@/components/panel/page-header";
import { SkeletonControl, SkeletonLine, SkeletonWords } from "@/components/panel/skeleton";
import {
  BAR,
  FACT,
  FACT_STATUS,
  HEAD,
  LIST,
  ROW,
  ROWS,
  TAB,
  TABS,
  WORK,
} from "@/components/panel/work-list";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";
import { cn } from "@/lib/utils";

import { FACT_COUNT, FACTS } from "./frame";
import { PRO_STATUSES } from "./pros";

const SHOWN = 5;
/** A `ListRow`'s own box (`components/panel/list-row.tsx`), as `SkeletonRow` repeats it. */
const LIST_ROW = "flex items-center gap-3 border-b border-panel-line px-4 last:border-b-0";

/**
 * The pros list's frame while the API answers, in the page's own layout: its heading and
 * sentence, the three tabs in the bar (each block holds its tab's words and a count's room),
 * then the header and rows of the table from 1024 px, a card per pro under that. Which tab is
 * open, the counts and each pro are only known when they arrive.
 */
export default async function ProsLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div aria-busy="true" className="flex max-w-6xl flex-col gap-6">
      <PageHeader title={t("admin.pros.title")} description={t("admin.pros.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.pros.loading")}
      </p>
      <div data-part="work" className={WORK}>
        <div aria-hidden data-part="bar" className={BAR}>
          <div data-part="tabs" className={TABS}>
            {PRO_STATUSES.map((status) => (
              <SkeletonControl key={status} className={cn(TAB, "border-transparent")}>
                {t(`admin.pros.status.${status}`)}
                <span className="ml-2 font-normal tabular-nums">0</span>
              </SkeletonControl>
            ))}
          </div>
        </div>
        <div data-part="list" className={LIST}>
          <div aria-hidden data-part="head" className={HEAD}>
            <span className="min-w-0 flex-1">
              <SkeletonWords>
                {`${t("admin.pros.columns.pro")} · ${t("admin.pros.columns.categories")}`}
              </SkeletonWords>
            </span>
            <div className={FACTS}>
              <SkeletonWords>{t("admin.pros.columns.documents")}</SkeletonWords>
              <SkeletonWords className="lg:ml-auto">{t("admin.pros.columns.zips")}</SkeletonWords>
              <SkeletonWords>{t("admin.pros.columns.submitted")}</SkeletonWords>
            </div>
          </div>
          <ul aria-hidden className={ROWS}>
            {Array.from({ length: SHOWN }, (_, row) => (
              <li key={row} className={cn(LIST_ROW, ROW_DENSITY.comfortable, ROW)}>
                <div className="flex min-w-0 flex-1 flex-col">
                  <SkeletonLine className="w-36" />
                  <SkeletonLine size="xs" className="w-28" />
                </div>
                <div className="shrink-0">
                  <div data-part="facts" className={FACTS}>
                    {/* Each fact holds words it will say, unseen, so it sits on its line as the
                        real one does: a document waiting, a few ZIPs, nothing to review. */}
                    <div className={FACT_STATUS}>
                      <SkeletonControl className={cn(BADGE, "tabular-nums")}>
                        {t("admin.pros.documentCount.pending", { count: 1 })}
                      </SkeletonControl>
                    </div>
                    <div className={cn(FACT, FACT_COUNT)}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.pros.columns.zips")}
                      </SkeletonWords>
                      <SkeletonWords className="tabular-nums lg:ml-auto">00</SkeletonWords>
                    </div>
                    <div className={FACT}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.pros.columns.submitted")}
                      </SkeletonWords>
                      {/* The caption's words, set as the page sets them: a line of their own on
                          a phone, inside a body line of the fact from 1024 px. */}
                      <SkeletonWords className="text-xs lg:text-sm">
                        <span className="text-xs">{t("admin.pros.nothingPending")}</span>
                      </SkeletonWords>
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
