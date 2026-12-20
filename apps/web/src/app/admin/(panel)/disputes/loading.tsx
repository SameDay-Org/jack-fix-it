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

import { DISPUTE_FILTERS } from "./disputes";

const ROWS = 6;
/** The table's columns, each with a block about as wide as what the page writes in it. */
const COLUMNS = [
  ["request", "w-[4.5rem]"],
  ["reason", "w-20"],
  ["parties", "w-44"],
  ["money", "w-36"],
  ["age", "w-44"],
  ["status", "w-14"],
] as const;
/** The box of a filter's tab: its own classes, without the colors. */
const PILL = "inline-flex h-9 items-center rounded-pill px-4 text-sm font-semibold";
const SURFACE = "rounded-md bg-panel-raised ring-1 ring-panel-line ring-inset";
/** Two amounts as the page writes them, for their width alone. */
const AMOUNTS = "$000.00 / $000.00";

/**
 * The list's frame while the API answers, in the page's own layout: its heading and sentence,
 * the filters (each block holds its tab's words, so it is as wide as the tab), then the list as
 * the page draws it: one table from 1024 px, with the page's own column names unseen in its
 * head, and a card per dispute under that. What a dispute's own words do to its row (a long
 * reason, two long names) is only known when it arrives.
 */
export default async function DisputesLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  return (
    <div className="flex max-w-6xl flex-col gap-6" aria-busy="true">
      <PageHeader title={t("admin.disputes.title")} description={t("admin.disputes.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.disputes.loading")}
      </p>
      <div aria-hidden data-part="control" className="flex flex-wrap gap-2">
        {DISPUTE_FILTERS.map((value) => (
          <SkeletonControl key={value} className={PILL}>
            {t(`admin.disputes.filter.${value}`)}
          </SkeletonControl>
        ))}
      </div>
      <div
        aria-hidden
        data-skeleton="table"
        className={`hidden overflow-hidden lg:block ${SURFACE}`}
      >
        <table className="w-full text-left text-sm">
          <thead className="bg-panel-sunken text-xs font-semibold uppercase">
            <tr>
              {COLUMNS.map(([column]) => (
                <th
                  key={column}
                  scope="col"
                  className={column === "money" ? "px-4 py-3 text-right" : "px-4 py-3"}
                >
                  <span className="invisible">{t(`admin.disputes.columns.${column}`)}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-panel-line">
            {Array.from({ length: ROWS }, (_, index) => (
              <tr key={index} data-skeleton="table-row" className="align-middle">
                {COLUMNS.map(([column, width]) => (
                  <td key={column} className="px-4 py-3">
                    {column === "age" || column === "status" ? (
                      <Skeleton className={`h-6 rounded-pill ${width}`} />
                    ) : (
                      <SkeletonLine className={column === "money" ? `ml-auto ${width}` : width} />
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul aria-hidden className="flex flex-col gap-3 lg:hidden">
        {Array.from({ length: ROWS }, (_, index) => (
          <li key={index}>
            <div data-skeleton="row" className={`flex flex-col gap-3 px-4 py-4 ${SURFACE}`}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <SkeletonLine size="base" className="w-20" />
                <Skeleton className="h-6 w-14 rounded-pill" />
              </div>
              <SkeletonLine className="w-20" />
              <SkeletonLine className="w-44" />
              {/* The card names its amounts, as the table's head does: the name is the page's. */}
              <SkeletonWords className="text-sm tabular-nums">
                {t("admin.disputes.columns.money")}: {AMOUNTS}
              </SkeletonWords>
              <Skeleton className="h-[1.625rem] w-44 rounded-pill" />
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
