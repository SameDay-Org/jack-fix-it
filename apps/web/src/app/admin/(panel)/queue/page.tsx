import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { Badge } from "@/components/panel/badge";
import { Button, buttonClass } from "@/components/panel/button";
import { Count } from "@/components/panel/count";
import { EmptyState } from "@/components/panel/empty-state";
import { ErrorState } from "@/components/panel/error-state";
import { Input, Label, Select } from "@/components/panel/field";
import { ListRow } from "@/components/panel/list-row";
import { LiveRows } from "@/components/panel/live-rows";
import { PageHeader } from "@/components/panel/page-header";
import { PanelUpdated } from "@/components/panel/shell-slots";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";
import { cn } from "@/lib/utils";

import { LocalTime } from "../local-time";
import { AutoRefresh } from "./auto-refresh";
import { ContactTimer } from "./contact-timer";
import { FilterBar } from "./filter-bar";
import {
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
  PAGING,
  ROW,
  ROWS,
  TAB,
  TAB_REACH,
  WORK,
} from "./frame";
import {
  ageOf,
  apiQuery,
  ASSIGNED,
  awaitsFirstContact,
  BUCKET_TABS,
  type Category,
  categoryName,
  QUEUE_PATH,
  QUEUE_TABS,
  queueHref,
  type QueuePage,
  queueRefreshMs,
  type QueueSummary,
  type QueueTab,
  REQUEST_STATUSES,
  requestHref,
  toFilters,
  toTab,
} from "./queue";
import { StatusBadge } from "./status-badge";

const FOCUS =
  "outline-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink";
const LABEL = cn(FIELD_LABEL, "text-panel-muted");

/** `load`'s answer, or null when the API cannot be read. */
async function attempt<T>(load: () => Promise<T>): Promise<T | null> {
  try {
    return await load();
  } catch {
    return null;
  }
}

/**
 * The BDC's operations queue (D16.2, #81): the requests by bucket, each tab with its count,
 * the first-contact timer running on the ones nobody has contacted yet, filters and a search
 * by request code. It reads itself again every half minute. No contact detail is here: the
 * phone, the email and the address are on the request's card.
 *
 * One dense list (#780): each request is a row whose facts come in one order (who and what,
 * status, first contact, age, who holds it), under the header that names them from 1024 px
 * and as a card with the same facts, each with its name, under that. The whole row opens the
 * request. The filters stay in reach while the list scrolls.
 */
export default async function QueuePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const query = await searchParams;
  const tab = toTab(query.tab);
  const filters = toFilters(query);
  const cursor = typeof query.cursor === "string" && query.cursor ? query.cursor : undefined;
  const auth = await staffAuth();
  const [page, summary, categories] = await Promise.all([
    attempt<QueuePage>(() =>
      apiGet("/v1/admin/requests", { ...auth, query: apiQuery(tab, filters, cursor) }),
    ),
    attempt<QueueSummary>(() => apiGet("/v1/admin/requests/summary", auth)),
    attempt<Category[]>(() => apiGet("/v1/categories", { cache: "no-store" })),
  ]);
  const now = new Date();
  const applied = Object.values(filters).filter(Boolean).length;
  const filtered = applied > 0;
  const timerText = { left: t("admin.queue.timer.left"), late: t("admin.queue.timer.late") };

  return (
    <div className="flex max-w-6xl flex-col gap-6">
      <AutoRefresh everyMs={queueRefreshMs()} />
      {page ? <PanelUpdated at={now.toISOString()} /> : null}
      <PageHeader title={t("admin.queue.title")} description={t("admin.queue.subtitle")} />
      <nav
        data-part="tabs"
        aria-label={t("admin.queue.tabsLabel")}
        className="flex flex-wrap gap-2"
      >
        {QUEUE_TABS.map((value) => {
          const count = bucketCount(summary, value);
          return (
            <Link
              key={value}
              href={queueHref(value, filters)}
              aria-current={value === tab ? "true" : undefined}
              className={cn(
                TAB,
                TAB_REACH,
                FOCUS,
                "group/tab",
                value === tab
                  ? "border-panel-ink bg-panel-ink text-panel-raised"
                  : "border-panel-line bg-panel-raised text-panel-ink hover:bg-panel-sunken",
              )}
            >
              {t(`admin.queue.tabs.${value}`)}
              {count === null ? null : (
                <Count
                  value={count}
                  locale={locale}
                  className="font-normal text-panel-muted group-aria-[current=true]/tab:text-panel-raised"
                />
              )}
            </Link>
          );
        })}
      </nav>
      <div data-part="work" className={WORK}>
        <FilterBar
          toggle={t("admin.queue.filters.toggle")}
          applied={filtered ? t("admin.queue.filters.applied", { count: applied }) : null}
        >
          <form
            method="get"
            action={QUEUE_PATH}
            aria-label={t("admin.queue.filters.label")}
            data-part="fields"
            className={FIELDS}
          >
            {tab === "new" ? null : <input type="hidden" name="tab" value={tab} />}
            <div className={FIELD_WIDE}>
              <Label htmlFor="queue-q" className={LABEL}>
                {t("admin.queue.filters.search")}
              </Label>
              <Input
                id="queue-q"
                name="q"
                defaultValue={filters.q ?? ""}
                placeholder={t("admin.queue.filters.searchPlaceholder")}
                maxLength={16}
                pattern="[A-Za-z0-9\-]{1,16}"
                autoComplete="off"
              />
            </div>
            <div className={FIELD}>
              <Label htmlFor="queue-status" className={LABEL}>
                {t("admin.queue.filters.status")}
              </Label>
              <Select id="queue-status" name="status" defaultValue={filters.status ?? ""}>
                <option value="">{t("admin.queue.filters.any")}</option>
                {REQUEST_STATUSES.map((status) => (
                  <option key={status} value={status}>
                    {t(`admin.queue.status.${status}`)}
                  </option>
                ))}
              </Select>
            </div>
            <div className={FIELD}>
              <Label htmlFor="queue-category" className={LABEL}>
                {t("admin.queue.filters.category")}
              </Label>
              <Select
                id="queue-category"
                name="category_id"
                defaultValue={filters.categoryId ?? ""}
              >
                <option value="">{t("admin.queue.filters.any")}</option>
                {(categories ?? []).map((category) => (
                  <option key={category.id} value={category.id}>
                    {categoryName(category, locale)}
                  </option>
                ))}
              </Select>
            </div>
            <div className={FIELD_ZIP}>
              <Label htmlFor="queue-zip" className={LABEL}>
                {t("admin.queue.filters.zip")}
              </Label>
              <Input
                id="queue-zip"
                name="zip"
                defaultValue={filters.zip ?? ""}
                inputMode="numeric"
                maxLength={5}
                pattern="[0-9]{5}"
                autoComplete="off"
              />
            </div>
            {/* "Mine" is already one holder's list. */}
            {tab === "mine" ? null : (
              <div className={FIELD}>
                <Label htmlFor="queue-assigned" className={LABEL}>
                  {t("admin.queue.filters.assigned")}
                </Label>
                <Select
                  id="queue-assigned"
                  name="assigned"
                  defaultValue={filters.assigned ?? "any"}
                >
                  {ASSIGNED.map((value) => (
                    <option key={value} value={value}>
                      {t(`admin.queue.filters.assignedTo.${value}`)}
                    </option>
                  ))}
                </Select>
              </div>
            )}
            <div className={FIELD_ACTIONS}>
              <Button type="submit" variant="primary">
                {t("admin.queue.filters.apply")}
              </Button>
              {filtered ? (
                <Link href={queueHref(tab)} className={buttonClass()}>
                  {t("admin.queue.filters.clear")}
                </Link>
              ) : null}
            </div>
          </form>
        </FilterBar>
        {page === null ? (
          <ErrorState
            title={t("admin.queue.loadError")}
            action={
              <Link href={queueHref(tab, filters)} className={buttonClass()}>
                {t("admin.queue.retry")}
              </Link>
            }
          />
        ) : page.items.length === 0 ? (
          // Past the last page, or filtered down to nothing: not "the bucket is empty".
          <EmptyState
            title={
              cursor
                ? t("admin.queue.noMore")
                : filtered
                  ? t("admin.queue.noMatch")
                  : t(`admin.queue.empty.${tab}`)
            }
            action={
              cursor ? (
                <Link href={queueHref(tab, filters)} className={buttonClass()}>
                  {t("admin.queue.first")}
                </Link>
              ) : filtered ? (
                <Link href={queueHref(tab)} className={buttonClass()}>
                  {t("admin.queue.filters.clear")}
                </Link>
              ) : undefined
            }
          />
        ) : (
          <>
            <div data-part="list" className={LIST}>
              {/* For the eye: each row says its facts' names itself (`Fact`). */}
              <div aria-hidden data-part="head" className={cn(HEAD, "text-panel-muted")}>
                <span className="min-w-0 flex-1">{t("admin.queue.columns.request")}</span>
                <div className={FACTS}>
                  <span>{t("admin.queue.columns.status")}</span>
                  <span>{t("admin.queue.columns.firstContact")}</span>
                  <span className={FACT_AGE}>{t("admin.queue.columns.age")}</span>
                  <span>{t("admin.queue.columns.agent")}</span>
                </div>
              </div>
              <LiveRows className={ROWS}>
                {page.items.map((item) => {
                  const age = ageOf(item.created_at, now.getTime());
                  return (
                    <ListRow
                      key={item.id}
                      href={requestHref(item.id)}
                      wrap
                      className={ROW}
                      title={
                        <>
                          <span className="tabular-nums">{item.public_code}</span>{" "}
                          <span className="font-normal">
                            {item.customer_deleted
                              ? t("admin.deletedUser")
                              : (item.customer_name ?? t("admin.queue.noName"))}
                          </span>
                          {item.urgency ? (
                            <>
                              {" "}
                              <Badge tone="urgent" className="align-middle">
                                <TriangleAlert aria-hidden className="size-3.5 text-panel-danger" />
                                {t("admin.queue.urgent")}
                              </Badge>
                            </>
                          ) : null}
                        </>
                      }
                      meta={
                        <>
                          <span className="sr-only">{t("admin.queue.columns.category")}: </span>
                          {item.category
                            ? categoryName(item.category, locale)
                            : t("admin.queue.unclassified")}
                          {" · "}
                          <span className="tabular-nums">{item.zip_code}</span>
                        </>
                      }
                      trailing={
                        <div data-part="facts" className={FACTS}>
                          <div className={FACT_STATUS}>
                            <span className="sr-only">{t("admin.queue.columns.status")}: </span>
                            <StatusBadge status={item.status}>
                              {t(`admin.queue.status.${item.status}`)}
                            </StatusBadge>
                            {/* Where every bucket is mixed, each row says which one it is in. */}
                            {(tab === "all" || tab === "mine") && item.bucket !== "other" ? (
                              <Badge>{t(`admin.queue.tabs.${item.bucket}`)}</Badge>
                            ) : null}
                          </div>
                          <Fact label={t("admin.queue.columns.firstContact")}>
                            {awaitsFirstContact(item) ? (
                              <ContactTimer
                                createdAt={item.created_at}
                                dueAt={item.first_contact_due_at}
                                serverNow={now.toISOString()}
                                text={timerText}
                              />
                            ) : item.first_contact_at ? (
                              <span className="text-xs text-panel-muted">
                                {t("admin.queue.timer.contacted")}{" "}
                                <LocalTime iso={item.first_contact_at} locale={locale} />
                              </span>
                            ) : (
                              <span className="text-xs text-panel-muted">
                                {t("admin.queue.timer.none")}
                              </span>
                            )}
                          </Fact>
                          <Fact label={t("admin.queue.columns.age")} className={FACT_AGE}>
                            <span className="text-panel-ink tabular-nums">
                              {t(`admin.queue.age.${age.unit}`, { count: age.count })}
                            </span>
                          </Fact>
                          <Fact label={t("admin.queue.columns.agent")}>
                            {item.assigned_agent ? (
                              <span className="min-w-0 break-words text-panel-ink">
                                {item.assigned_agent.name ?? t("admin.queue.agentNoName")}
                              </span>
                            ) : (
                              <span className="text-panel-muted">
                                {t("admin.queue.unassigned")}
                              </span>
                            )}
                          </Fact>
                        </div>
                      }
                    />
                  );
                })}
              </LiveRows>
            </div>
            {cursor || page.next_cursor ? (
              <div data-part="paging" className={PAGING}>
                {cursor ? (
                  <Link href={queueHref(tab, filters)} className={buttonClass()}>
                    {t("admin.queue.first")}
                  </Link>
                ) : null}
                {page.next_cursor ? (
                  <Link href={queueHref(tab, filters, page.next_cursor)} className={buttonClass()}>
                    {t("admin.queue.more")}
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

/**
 * One fact of a row. Its name is written beside it on a phone, where no header names the
 * columns, and kept for a screen reader from 1024 px, where the header is only for the eye.
 */
function Fact({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn(FACT, className)}>
      <span className="shrink-0 text-xs text-panel-muted lg:sr-only">{label}</span>
      {children}
    </div>
  );
}

/** A tab's count from the summary; "mine" has none, and none shows without an answer. */
function bucketCount(summary: QueueSummary | null, tab: QueueTab): number | null {
  if (summary === null || tab === "mine") return null;
  const bucket = BUCKET_TABS.find((value) => value === tab);
  return bucket ? summary[bucket] : summary.all;
}
