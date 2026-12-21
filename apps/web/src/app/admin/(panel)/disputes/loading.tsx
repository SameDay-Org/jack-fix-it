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

import { DISPUTE_FILTERS } from "./disputes";
import { FACT_MONEY, FACTS } from "./frame";

const SHOWN = 6;
/** A `ListRow`'s own box (`components/panel/list-row.tsx`), as `SkeletonRow` repeats it. */
const LIST_ROW = "flex items-center gap-3 border-b border-panel-line px-4 last:border-b-0";
/** Two amounts as the page writes them, for their width alone. */
const AMOUNTS = "$000.00 / $000.00";

/**
 * The disputes list's frame while the API answers, in the page's own layout: its heading and
 * sentence, the two tabs in the bar (each block holds its tab's words, so it is as wide as the
 * tab), then the header and rows of the table from 1024 px, a card per dispute under that.
 * Which tab is open and what each dispute says (a long reason, two long names) are only known
 * when they arrive.
 */
export default async function DisputesLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div aria-busy="true" className="flex max-w-6xl flex-col gap-6">
      <PageHeader title={t("admin.disputes.title")} description={t("admin.disputes.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.disputes.loading")}
      </p>
      <div data-part="work" className={WORK}>
        <div aria-hidden data-part="bar" className={BAR}>
          <div data-part="tabs" className={TABS}>
            {DISPUTE_FILTERS.map((value) => (
              <SkeletonControl key={value} className={cn(TAB, "border-transparent")}>
                {t(`admin.disputes.filter.${value}`)}
              </SkeletonControl>
            ))}
          </div>
        </div>
        <div data-part="list" className={LIST}>
          <div aria-hidden data-part="head" className={HEAD}>
            <span className="min-w-0 flex-1">
              <SkeletonWords>{t("admin.disputes.columns.request")}</SkeletonWords>
            </span>
            <div className={FACTS}>
              <SkeletonWords>{t("admin.disputes.columns.status")}</SkeletonWords>
              <SkeletonWords>{t("admin.disputes.columns.age")}</SkeletonWords>
              <SkeletonWords className="lg:ml-auto">
                {t("admin.disputes.columns.money")}
              </SkeletonWords>
            </div>
          </div>
          <ul aria-hidden className={ROWS}>
            {Array.from({ length: SHOWN }, (_, row) => (
              <li key={row} className={cn(LIST_ROW, ROW_DENSITY.comfortable, ROW)}>
                <div className="flex min-w-0 flex-1 flex-col">
                  <SkeletonLine className="w-44" />
                  <SkeletonLine size="xs" className="w-24" />
                </div>
                <div className="shrink-0">
                  <div data-part="facts" className={FACTS}>
                    {/* Each fact holds words it will say, unseen, so it sits on its line as the
                        real one does: open, a wait in hours, two amounts. */}
                    <div className={FACT_STATUS}>
                      <SkeletonControl className={BADGE}>
                        {t("admin.disputes.status.open")}
                      </SkeletonControl>
                    </div>
                    <div className={FACT}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.disputes.columns.age")}
                      </SkeletonWords>
                      <SkeletonControl className={cn(BADGE, "whitespace-nowrap tabular-nums")}>
                        {t("admin.disputes.age.hours", { count: 0 })}
                      </SkeletonControl>
                    </div>
                    <div className={cn(FACT, FACT_MONEY)}>
                      <SkeletonWords className="shrink-0 text-xs lg:hidden">
                        {t("admin.disputes.columns.money")}
                      </SkeletonWords>
                      <SkeletonWords className="tabular-nums lg:ml-auto">{AMOUNTS}</SkeletonWords>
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
