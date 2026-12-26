import Link from "next/link";

import { Badge } from "@/components/panel/badge";
import { buttonClass } from "@/components/panel/button";
import { EmptyState } from "@/components/panel/empty-state";
import { ErrorState } from "@/components/panel/error-state";
import { ListRow } from "@/components/panel/list-row";
import { PageHeader } from "@/components/panel/page-header";
import { WorkBar } from "@/components/panel/work-bar";
import {
  FACT_STATUS,
  HEAD,
  LIST,
  ListFact,
  ListTabs,
  PAGING,
  ROW,
  ROWS,
  WORK,
} from "@/components/panel/work-list";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet, lacksPermission } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";
import { cn } from "@/lib/utils";

import { LocalTime } from "../local-time";
import { NoAccess } from "../no-access";
import { single } from "../support/tickets";
import { FACT_COUNT, FACTS } from "./frame";
import {
  categoryName,
  listHref,
  PRO_STATUSES,
  proHref,
  type ProPage,
  type ProStatus,
  toStatus,
} from "./pros";
import { StatusBadge } from "./status-badge";

const DOCUMENT_STATUSES = ["pending", "approved", "rejected"] as const;

/** One page of the list, null when the API cannot be read, or that it is not the reader's to see. */
async function loadPros(
  auth: RequestInit,
  status: ProStatus,
  cursor: string | undefined,
): Promise<ProPage | "no_access" | null> {
  try {
    return await apiGet("/v1/admin/pros", { ...auth, query: { status, cursor } });
  } catch (failure) {
    return lacksPermission(failure) ? "no_access" : null;
  }
}

/**
 * The pros by verification status (D7.4, #41): the ones waiting for a decision first, newest
 * first. Only an approved pro receives requests, so this is where a pro starts working. The
 * list carries no contact detail; the documents are on the pro's page.
 */
export default async function ProsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const query = await searchParams;
  const status = toStatus(query.status);
  const cursor = single(query.cursor);
  const page = await loadPros(await staffAuth(), status, cursor);
  if (page === "no_access") return <NoAccess title={t("admin.pros.title")} t={t} />;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t("admin.pros.title")} description={t("admin.pros.subtitle")} />
      <div data-part="work" className={WORK}>
        <WorkBar>
          {/* The API counts every pro of each status; without an answer, no number. */}
          <ListTabs
            label={t("admin.pros.filter.label")}
            current={status}
            locale={locale}
            tabs={PRO_STATUSES.map((value) => ({
              key: value,
              href: listHref(value),
              label: t(`admin.pros.status.${value}`),
              count: page ? page.counts[value] : null,
            }))}
          />
        </WorkBar>
        {page === null ? (
          <ErrorState
            title={t("admin.pros.loadError")}
            action={
              <Link href={listHref(status)} className={buttonClass()}>
                {t("admin.pros.retry")}
              </Link>
            }
          />
        ) : page.items.length === 0 ? (
          // Past the last page (the older pros changed status meanwhile): not "none".
          <EmptyState
            title={cursor ? t("admin.pros.noOlder") : t(`admin.pros.empty.${status}`)}
            action={
              cursor ? (
                <Link href={listHref(status)} className={buttonClass()}>
                  {t("admin.pros.newest")}
                </Link>
              ) : undefined
            }
          />
        ) : (
          <>
            <div data-part="list" className={LIST}>
              {/* For the eye: each row says its facts' names itself (`ListFact`). */}
              <div aria-hidden data-part="head" className={cn(HEAD, "text-panel-muted")}>
                {/* The first column holds the name and, under it, the categories, as develop's
                    columns named them. */}
                <span className="min-w-0 flex-1">
                  {`${t("admin.pros.columns.pro")} · ${t("admin.pros.columns.categories")}`}
                </span>
                <div className={FACTS}>
                  <span>{t("admin.pros.columns.documents")}</span>
                  <span className={FACT_COUNT}>{t("admin.pros.columns.zips")}</span>
                  <span>{t("admin.pros.columns.submitted")}</span>
                </div>
              </div>
              <ul className={ROWS}>
                {page.items.map((pro) => {
                  const documents =
                    pro.documents.pending + pro.documents.approved + pro.documents.rejected;
                  return (
                    <ListRow
                      key={pro.id}
                      href={proHref(pro.id)}
                      wrap
                      className={ROW}
                      title={
                        <>
                          {pro.pro_deleted
                            ? t("admin.deletedUser")
                            : (pro.name ?? t("admin.pros.noName"))}
                          {pro.payouts_enabled ? null : (
                            <>
                              {" "}
                              {/* Set on the line's top, its 24 px kept inside the 20 px line by
                                  its margins: the row is as tall as a row without it, as its
                                  loading view is. */}
                              <Badge className="-my-0.5 align-top">
                                {t("admin.pros.noPayouts")}
                              </Badge>
                            </>
                          )}
                        </>
                      }
                      meta={
                        <>
                          <span className="sr-only">{t("admin.pros.columns.categories")}: </span>
                          {pro.categories.length > 0
                            ? pro.categories
                                .map((category) => categoryName(category, locale))
                                .join(", ")
                            : t("admin.pros.noCategories")}
                        </>
                      }
                      trailing={
                        <div data-part="facts" className={FACTS}>
                          <div className={FACT_STATUS}>
                            <span className="sr-only">{t("admin.pros.columns.documents")}: </span>
                            {DOCUMENT_STATUSES.map((kind) =>
                              pro.documents[kind] > 0 ? (
                                <StatusBadge key={kind} status={kind} className="tabular-nums">
                                  {t(`admin.pros.documentCount.${kind}`, {
                                    count: pro.documents[kind],
                                  })}
                                </StatusBadge>
                              ) : null,
                            )}
                            {documents === 0 ? (
                              <span className="text-sm text-panel-muted">
                                {t("admin.pros.noDocuments")}
                              </span>
                            ) : null}
                          </div>
                          <ListFact label={t("admin.pros.columns.zips")} className={FACT_COUNT}>
                            <span className="text-panel-ink tabular-nums">{pro.zip_count}</span>
                          </ListFact>
                          <ListFact label={t("admin.pros.columns.submitted")}>
                            {pro.submitted_at ? (
                              <span className="text-panel-ink">
                                <LocalTime iso={pro.submitted_at} locale={locale} />
                              </span>
                            ) : (
                              <span className="text-xs text-panel-muted">
                                {t("admin.pros.nothingPending")}
                              </span>
                            )}
                          </ListFact>
                        </div>
                      }
                    />
                  );
                })}
              </ul>
            </div>
            {cursor || page.next_cursor ? (
              <div data-part="paging" className={PAGING}>
                {cursor ? (
                  <Link href={listHref(status)} className={buttonClass()}>
                    {t("admin.pros.newest")}
                  </Link>
                ) : null}
                {page.next_cursor ? (
                  <Link href={listHref(status, page.next_cursor)} className={buttonClass()}>
                    {t("admin.pros.older")}
                  </Link>
                ) : null}
              </div>
            ) : null}
          </>
        )}
      </div>
    </div>
  );
}
