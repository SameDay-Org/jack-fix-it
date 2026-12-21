import Link from "next/link";

import { buttonClass } from "@/components/panel/button";
import { EmptyState } from "@/components/panel/empty-state";
import { ErrorState } from "@/components/panel/error-state";
import { ListRow } from "@/components/panel/list-row";
import { PageHeader } from "@/components/panel/page-header";
import { WorkBar } from "@/components/panel/work-bar";
import {
  FACT,
  FACT_STATUS,
  HEAD,
  LIST,
  ListFact,
  ListTabs,
  ROW,
  ROWS,
  WORK,
} from "@/components/panel/work-list";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";
import { cn } from "@/lib/utils";

import { LocalTime } from "../local-time";
import { AgeTimer, type AgeTimerText } from "./age-timer";
import { disputeAgeLimits } from "./config";
import {
  DISPUTE_FILTERS,
  disputeHref,
  type DisputeItem,
  type DisputeStatus,
  formatMoney,
  listHref,
  toFilter,
} from "./disputes";
import { FACT_MONEY, FACTS } from "./frame";
import { RefundFailedChip, StatusBadge } from "./status-badge";

/** The list, oldest first, or null when the API cannot be read (shown as the error state). */
async function loadDisputes(
  auth: RequestInit,
  filter: DisputeStatus,
): Promise<DisputeItem[] | null> {
  try {
    const page = await apiGet("/v1/admin/disputes", { ...auth, query: { status: filter } });
    return page.disputes;
  } catch {
    return null;
  }
}

type T = Awaited<ReturnType<typeof getT>>;

/**
 * The disputes customers opened on finished jobs (#83), for agents and admins: open ones by
 * default, the longest waiting on top, with how long each has waited (amber, then red), or the
 * resolved ones. A work list (docs/design/panel.md): one dense table from 1024 px, a card per
 * dispute under it, each row a link to the dispute's page, whose every read the API records.
 */
export default async function DisputesPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const filter = toFilter((await searchParams).status);
  const disputes = await loadDisputes(await staffAuth(), filter);
  const serverNow = new Date().toISOString();
  const limits = disputeAgeLimits();
  const ageText: AgeTimerText = {
    minutes: t("admin.disputes.age.minutes"),
    hours: t("admin.disputes.age.hours"),
    days: t("admin.disputes.age.days"),
    warn: t("admin.disputes.age.warn"),
    late: t("admin.disputes.age.late"),
  };

  return (
    <div className="flex max-w-6xl flex-col gap-6">
      <PageHeader title={t("admin.disputes.title")} description={t("admin.disputes.subtitle")} />
      <div data-part="work" className={WORK}>
        <WorkBar>
          <ListTabs
            label={t("admin.disputes.filter.label")}
            current={filter}
            locale={locale}
            tabs={DISPUTE_FILTERS.map((value) => ({
              key: value,
              href: listHref(value),
              label: t(`admin.disputes.filter.${value}`),
            }))}
          />
        </WorkBar>
        {disputes === null ? (
          <ErrorState
            title={t("admin.disputes.loadError")}
            action={
              <Link href={listHref(filter)} className={buttonClass()}>
                {t("admin.disputes.retry")}
              </Link>
            }
          />
        ) : disputes.length === 0 ? (
          <EmptyState title={t(`admin.disputes.empty.${filter}`)} />
        ) : (
          <div data-part="list" className={LIST}>
            {/* For the eye: each row says its facts' names itself (`ListFact`). The first
                column holds the code and the two people, the customer first, as develop's
                columns named them. */}
            <div aria-hidden data-part="head" className={cn(HEAD, "text-panel-muted")}>
              <span className="min-w-0 flex-1">
                {`${t("admin.disputes.columns.request")} · ${t("admin.disputes.columns.parties")}`}
              </span>
              <div className={FACTS}>
                <span>{t("admin.disputes.columns.status")}</span>
                <span>{t("admin.disputes.columns.age")}</span>
                <span className={FACT_MONEY}>{t("admin.disputes.columns.money")}</span>
              </div>
            </div>
            <ul className={ROWS}>
              {disputes.map((dispute) => (
                <ListRow
                  key={dispute.id}
                  href={disputeHref(dispute.id)}
                  wrap
                  className={ROW}
                  title={
                    <>
                      <span className="tabular-nums">{dispute.public_code}</span>{" "}
                      <span className="font-normal">
                        <span className="sr-only">{t("admin.disputes.columns.parties")}: </span>
                        {dispute.customer_deleted
                          ? t("admin.deletedUser")
                          : (dispute.customer_first_name ?? t("admin.disputes.noName"))}
                        <span className="text-panel-muted"> · </span>
                        {dispute.pro_deleted
                          ? t("admin.deletedUser")
                          : (dispute.pro_first_name ?? t("admin.disputes.noName"))}
                      </span>
                    </>
                  }
                  meta={
                    <>
                      <span className="sr-only">{t("admin.disputes.columns.reason")}: </span>
                      {t(`admin.disputes.reason.${dispute.reason_code}`)}
                    </>
                  }
                  trailing={
                    <div data-part="facts" className={FACTS}>
                      <div className={FACT_STATUS}>
                        <span className="sr-only">{t("admin.disputes.columns.status")}: </span>
                        <StatusBadge status={dispute.status}>
                          {dispute.resolution
                            ? t(`admin.disputes.resolution.${dispute.resolution}`)
                            : t(`admin.disputes.status.${dispute.status}`)}
                        </StatusBadge>
                        {dispute.refund_failed ? (
                          <RefundFailedChip>{t("admin.disputes.refundFailed")}</RefundFailedChip>
                        ) : null}
                      </div>
                      {/* No name beside it: an open dispute's wait says it ("Opened 30 h ago"),
                          and a resolved one shows its date alone, as before. */}
                      <div className={FACT}>
                        {dispute.status === "open" ? (
                          <AgeTimer
                            openedAt={dispute.opened_at}
                            serverNow={serverNow}
                            limits={limits}
                            text={ageText}
                          />
                        ) : (
                          <span className="text-panel-ink">
                            <LocalTime
                              iso={dispute.resolved_at ?? dispute.opened_at}
                              locale={locale}
                            />
                          </span>
                        )}
                      </div>
                      <ListFact label={t("admin.disputes.columns.money")} className={FACT_MONEY}>
                        <span className="text-panel-ink tabular-nums">
                          {money(dispute, t, locale)}
                        </span>
                      </ListFact>
                    </div>
                  }
                />
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

/** What the customer paid (or that it is not on record), then what the pro is paid. */
function money(dispute: DisputeItem, t: T, locale: string): string {
  const total =
    dispute.customer_total_cents === null
      ? t("admin.disputes.notOnRecord")
      : formatMoney(dispute.customer_total_cents, dispute.currency, locale);
  return `${total} / ${formatMoney(dispute.pro_payout_cents, dispute.currency, locale)}`;
}
