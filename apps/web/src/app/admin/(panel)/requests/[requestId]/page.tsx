import type { components } from "@jack/shared";
import type { TFunction } from "i18next";
import { ExternalLink, Mail, MessageSquare, Phone, TriangleAlert } from "lucide-react";
import { cookies } from "next/headers";
import Link from "next/link";
import { notFound } from "next/navigation";

import { Badge } from "@/components/panel/badge";
import { buttonClass } from "@/components/panel/button";
import { ErrorState } from "@/components/panel/error-state";
import { PageHeader } from "@/components/panel/page-header";
import { PanelCrumb } from "@/components/panel/shell-slots";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { ApiError, apiGet, lacksPermission } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";
import { cn } from "@/lib/utils";

import { MARK_COOKIE, markOf } from "../../agents/mark";
import { LocalTime } from "../../local-time";
import { NoAccess } from "../../no-access";
import { ContactTimer } from "../../queue/contact-timer";
import {
  awaitsFirstContact,
  categoryName,
  contactLinks,
  formatUsd,
  isUuid,
  type RequestCard,
  namedGroup,
  requestHref,
  requestMediaHref,
} from "../../queue/queue";
import { StatusBadge } from "../../queue/status-badge";
import { businessTimeZone } from "../../kpis/config";
import {
  addNote,
  claimRequest,
  classifyRequest,
  markContacted,
  releaseRequest,
  scheduleFollowup,
} from "../actions";
import { classifiable, dayIn } from "../ops";
import { followupMaxDays } from "../ops-server";
import { ClaimControl } from "./claim-control";
import { intakeAnswerRows } from "./intake-answers";
import { ActionBar } from "./ops-controls";
import { actionBarText, FollowupsSection, NotesThread, opsText } from "./ops-sections";
import {
  ACTIONS,
  ASIDE,
  BackLink,
  BADGES,
  COLUMNS,
  FACTS,
  KEY_FACTS,
  KeyFact,
  Nothing,
  PAGE,
  PANEL,
  PARTS,
  ROW,
  Section,
  SUBHEAD,
  SURFACE,
  TERM,
} from "./section";

const FILE_LINK =
  "inline-flex min-h-12 items-center gap-1 self-start text-sm font-semibold text-panel-ink underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-panel-brand-ink lg:min-h-0";
/** A part's divider between what it says and what is filed under it. */
const SPLIT = "flex flex-col gap-2 border-t border-panel-line pt-4";
type CatalogCategory = components["schemas"]["CategoryOut"];

/**
 * The active categories with their intake questions; none when the API cannot say. They name
 * Classify's choices and the card's answers (#546). The list is public and the same for every
 * reader, so it is read at most once an hour, as the landing's services grid reads it (a card
 * view must not spend the public endpoint's rate limit; a category retired meanwhile is refused
 * by the API: category_inactive).
 */
async function loadCategories(): Promise<CatalogCategory[]> {
  try {
    return await apiGet("/v1/categories", { next: { revalidate: 3600 } });
  } catch {
    return [];
  }
}

/**
 * Who an admin may give a follow-up to: the active admins, and the agents who may work it (#945);
 * null (no picker) when unreadable.
 */
async function loadStaff(auth: RequestInit): Promise<{ id: string; name: string | null }[] | null> {
  try {
    const query = { permission: "manage_requests" } as const;
    const { staff } = await apiGet("/v1/admin/staff", { ...auth, query });
    return staff.map((member) => ({ id: member.id, name: member.first_name }));
  } catch {
    return null;
  }
}

/** The request, or why there is none to show. */
async function loadCard(
  auth: RequestInit,
  requestId: string,
): Promise<RequestCard | "not_found" | "no_access" | "error"> {
  try {
    return await apiGet("/v1/admin/requests/{request_id}", {
      ...auth,
      params: { request_id: requestId },
    });
  } catch (failure) {
    if (lacksPermission(failure)) return "no_access";
    return failure instanceof ApiError && failure.status === 404 ? "not_found" : "error";
  }
}

/** What the customer sees for this request, in the panel's words. */
function customerStatus(t: TFunction, key: string): string {
  const labels: Record<string, string> = {
    "customerStatus.requestReceived": t("admin.requests.customerStatus.requestReceived"),
    "customerStatus.reviewing": t("admin.requests.customerStatus.reviewing"),
    "customerStatus.findingAPro": t("admin.requests.customerStatus.findingAPro"),
    "customerStatus.quoteReady": t("admin.requests.customerStatus.quoteReady"),
    "customerStatus.scheduled": t("admin.requests.customerStatus.scheduled"),
    "customerStatus.professionalOnTheWay": t("admin.requests.customerStatus.professionalOnTheWay"),
    "customerStatus.inProgress": t("admin.requests.customerStatus.inProgress"),
    "customerStatus.waitingForConfirmation": t(
      "admin.requests.customerStatus.waitingForConfirmation",
    ),
    "customerStatus.completed": t("admin.requests.customerStatus.completed"),
    "customerStatus.needsAttention": t("admin.requests.customerStatus.needsAttention"),
    "customerStatus.cancelled": t("admin.requests.customerStatus.cancelled"),
  };
  return labels[key] ?? key;
}

/**
 * A request's card for the BDC (D16.2, #81): who to call and how (the `tel:`, `sms:` and
 * `mailto:` links are built here from the customer's phone and email), where, what was asked,
 * the media, the quotes, the job, and who holds the request. Reading this page is recorded by
 * the API, because it shows the customer's contacts. An id that is not a UUID never reaches
 * the API. Everything the customer or a pro wrote renders as plain text.
 */
export default async function RequestPage({ params }: { params: Promise<{ requestId: string }> }) {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const { requestId } = await params;
  const card = isUuid(requestId) ? await loadCard(await staffAuth(), requestId) : "not_found";
  // A request that does not exist answers 404, with its own heading (not-found.tsx, #494).
  if (card === "not_found") notFound();
  if (card === "no_access") return <NoAccess title={t("admin.queue.title")} t={t} />;
  const now = new Date();

  if (card === "error") {
    return (
      <div className={PAGE}>
        <BackLink label={t("admin.requests.back")} />
        <ErrorState
          title={t("admin.requests.loadError")}
          action={
            <Link href={requestHref(requestId)} className={buttonClass()}>
              {t("admin.queue.retry")}
            </Link>
          }
        />
      </div>
    );
  }

  // A deleted customer (#594) is not to be reached: the card shows neither phone nor email and
  // offers no Call, Text or Email link, even if the payload still carries them. Typed as
  // nullable here so the page handles a null email whatever the generated type says.
  const contact: { phone: string | null; email: string | null } = card.customer_deleted
    ? { phone: null, email: null }
    : { phone: card.customer.phone, email: card.customer.email };
  const links = contactLinks(contact);
  // A deleted account (#97) has no name any more: the API flags it and the card says so.
  const name = card.customer_deleted
    ? t("admin.deletedUser")
    : [card.customer.first_name, card.customer.last_name].filter(Boolean).join(" ") ||
      t("admin.queue.noName");
  const holder = card.assigned_agent;
  const mine = holder?.id === user.id;
  const mayRelease = holder !== null && (mine || user.role === "admin");
  // The BDC's actions (#82): shown only when the API says this reader may act on the request.
  const zone = businessTimeZone();
  const maxDays = followupMaxDays();
  const canClassify = card.actions_allowed && classifiable(card.status);
  const hasAnswers = Object.keys(card.intake_answers).length > 0;
  const staffMark = markOf((await cookies()).get(MARK_COOKIE)?.value);
  const [catalog, staff] = await Promise.all([
    canClassify || hasAnswers ? loadCategories() : Promise.resolve([]),
    card.actions_allowed && user.role === "admin"
      ? loadStaff(await staffAuth())
      : Promise.resolve(null),
  ]);
  const categories = canClassify
    ? catalog.map((category) => ({ id: category.id, name: categoryName(category, locale) }))
    : [];
  // The answers in the category's own words (#546); as stored when the catalog lacks them.
  const questions = catalog.find((category) => category.id === card.category?.id);
  const answers = intakeAnswerRows(card.intake_answers, questions?.intake_questions ?? [], locale, {
    yes: t("admin.requests.request.yes"),
    no: t("admin.requests.request.no"),
  });
  const group = namedGroup(card);
  const claimText = {
    claim: t("admin.requests.assignment.claim"),
    release: t("admin.requests.assignment.release"),
    saving: t("admin.requests.assignment.saving"),
    saved: t("admin.requests.assignment.saved"),
    errors: {
      held: t("admin.requests.assignment.errors.held"),
      not_found: t("admin.requests.assignment.errors.not_found"),
      forbidden: t("admin.requests.assignment.errors.forbidden"),
      // The card's own words for it: like its other actions, this one reads the card again.
      unconfirmed: t("admin.requests.ops.errors.unconfirmed"),
      unavailable: t("admin.requests.assignment.errors.unavailable"),
    },
  };

  return (
    <div className={PAGE}>
      <BackLink label={t("admin.requests.back")} />
      <PanelCrumb label={card.public_code} />
      <PageHeader
        title={card.public_code}
        description={
          <span data-part="badges" className={BADGES}>
            <StatusBadge status={card.status}>{t(`admin.queue.status.${card.status}`)}</StatusBadge>
            {card.urgency ? (
              <Badge tone="urgent">
                <TriangleAlert aria-hidden className="size-3.5 text-panel-danger" />
                {t("admin.queue.urgent")}
              </Badge>
            ) : null}
            {group ? <Badge>{t(`admin.queue.bucket.${group}`)}</Badge> : null}
          </span>
        }
      />
      <dl data-part="facts" className={cn(SURFACE, KEY_FACTS)}>
        <KeyFact term={t("admin.requests.category")}>
          {card.category ? categoryName(card.category, locale) : t("admin.queue.unclassified")}
        </KeyFact>
        <KeyFact term={t("admin.requests.created")}>
          <LocalTime iso={card.created_at} locale={locale} />
          <span className="block text-xs text-panel-muted">
            {t(`admin.requests.origin.${card.origin}`)}
          </span>
        </KeyFact>
        <KeyFact term={t("admin.requests.firstContact")}>
          {awaitsFirstContact(card) ? (
            <ContactTimer
              createdAt={card.created_at}
              dueAt={card.first_contact_due_at}
              serverNow={now.toISOString()}
              text={{ left: t("admin.queue.timer.left"), late: t("admin.queue.timer.late") }}
            />
          ) : card.first_contact_at ? (
            <LocalTime iso={card.first_contact_at} locale={locale} />
          ) : (
            t("admin.queue.timer.none")
          )}
        </KeyFact>
        {card.last_contact_at ? (
          <KeyFact term={t("admin.requests.lastContact")}>
            <LocalTime iso={card.last_contact_at} locale={locale} />
          </KeyFact>
        ) : null}
        <KeyFact term={t("admin.requests.customerSees")}>
          {customerStatus(t, card.customer_status)}
        </KeyFact>
        {card.next_action ? (
          <KeyFact
            term={t("admin.requests.nextAction")}
            className="col-span-full"
            valueClassName="break-words whitespace-pre-wrap"
          >
            {card.next_action}
          </KeyFact>
        ) : null}
      </dl>

      <div data-part="columns" className={COLUMNS}>
        <Section id="actions-title" title={t("admin.requests.ops.title")} className={ACTIONS}>
          <div className={PANEL}>
            <ActionBar
              allowed={card.actions_allowed}
              heldText={
                holder?.name
                  ? t("admin.requests.ops.heldBy", { name: holder.name })
                  : t("admin.requests.ops.heldByNoName")
              }
              addNote={addNote.bind(null, card.id)}
              markContacted={markContacted.bind(null, card.id)}
              classify={classifyRequest.bind(null, card.id)}
              schedule={scheduleFollowup.bind(null, card.id)}
              contacted={card.first_contact_at !== null}
              canClassify={canClassify && categories.length > 0}
              categories={categories}
              currentCategoryId={card.category?.id ?? null}
              staff={staff}
              staffMark={staffMark}
              selfId={user.id}
              days={{
                min: dayIn(now, zone),
                max: dayIn(now.getTime() + maxDays * 86_400_000, zone),
              }}
              text={actionBarText(t, maxDays, zone, locale)}
            />
          </div>
        </Section>

        <div data-part="aside" className={ASIDE}>
          <Section id="customer-title" title={t("admin.requests.customer.title")}>
            <div className={PANEL}>
              <dl className={FACTS}>
                <dt className={TERM}>{t("admin.requests.customer.name")}</dt>
                <dd className="font-semibold break-words text-panel-ink">{name}</dd>
                <dt className={TERM}>{t("admin.requests.customer.phone")}</dt>
                <dd className="break-words text-panel-ink">
                  {contact.phone ?? t("admin.requests.customer.noPhone")}
                </dd>
                <dt className={TERM}>{t("admin.requests.customer.email")}</dt>
                <dd className="break-all text-panel-ink">
                  {contact.email ?? t("admin.requests.customer.noEmail")}
                </dd>
                <dt className={TERM}>{t("admin.requests.customer.language")}</dt>
                <dd className="text-panel-ink">{card.customer.language.toUpperCase()}</dd>
                <dt className={TERM}>{t("admin.requests.customer.address")}</dt>
                <dd className="break-words text-panel-ink">
                  {card.address.line1}
                  {card.address.line2 ? `, ${card.address.line2}` : ""}
                  <br />
                  {card.address.city}, {card.address.state} {card.address.zip_code}
                </dd>
                {card.preferred_contact ? (
                  <>
                    <dt className={TERM}>{t("admin.requests.customer.prefers")}</dt>
                    <dd className="break-words text-panel-ink">{card.preferred_contact}</dd>
                  </>
                ) : null}
              </dl>
              {links.tel || links.sms || links.mailto ? (
                <div className="flex flex-wrap gap-2">
                  {links.tel ? (
                    <a href={links.tel} className={buttonClass()}>
                      <Phone aria-hidden className="size-4" />
                      {t("admin.requests.customer.call")}
                    </a>
                  ) : null}
                  {links.sms ? (
                    <a href={links.sms} className={buttonClass()}>
                      <MessageSquare aria-hidden className="size-4" />
                      {t("admin.requests.customer.text")}
                    </a>
                  ) : null}
                  {links.mailto ? (
                    <a href={links.mailto} className={buttonClass()}>
                      <Mail aria-hidden className="size-4" />
                      {t("admin.requests.customer.sendEmail")}
                    </a>
                  ) : null}
                </div>
              ) : null}
            </div>
          </Section>

          <Section id="holder-title" title={t("admin.requests.assignment.title")}>
            <div className={PANEL}>
              <p className="text-sm text-panel-ink">
                {holder === null
                  ? t("admin.requests.assignment.nobody")
                  : mine
                    ? t("admin.requests.assignment.you")
                    : t("admin.requests.assignment.heldBy", {
                        name: holder.name ?? t("admin.queue.agentNoName"),
                      })}
              </p>
              {/* Always the same control in the same place, so its last outcome survives the
                  card's refresh: a take that lost the race keeps its message once the button
                  is gone. */}
              <ClaimControl
                action={(mayRelease ? releaseRequest : claimRequest).bind(null, card.id)}
                kind={holder === null ? "claim" : mayRelease ? "release" : null}
                text={claimText}
              />
            </div>
          </Section>
        </div>

        <div data-part="parts" className={PARTS}>
          <NotesThread notes={card.notes} selfId={user.id} t={t} locale={locale} />
          <FollowupsSection
            followups={card.followups}
            requestId={card.id}
            self={user}
            t={t}
            locale={locale}
            zone={zone}
            nowMs={now.getTime()}
            text={opsText(t, maxDays)}
          />

          <Section id="request-title" title={t("admin.requests.request.title")}>
            <div className={PANEL}>
              <p className="text-sm break-words whitespace-pre-wrap text-panel-ink">
                {card.description}
              </p>
              {answers.length > 0 || card.preferred_date ? (
                <dl className={FACTS}>
                  {card.preferred_date ? (
                    <>
                      <dt className={TERM}>{t("admin.requests.request.preferred")}</dt>
                      <dd className="text-panel-ink">
                        {new Intl.DateTimeFormat(locale, {
                          dateStyle: "medium",
                          timeZone: "UTC",
                        }).format(new Date(`${card.preferred_date}T00:00:00Z`))}
                        {card.preferred_period
                          ? ` · ${t(`admin.requests.request.period.${card.preferred_period}`)}`
                          : ""}
                      </dd>
                    </>
                  ) : null}
                  {answers.map((row) => (
                    <div key={row.key} className="contents">
                      <dt className={cn(TERM, "break-words")}>{row.question}</dt>
                      <dd className="break-words whitespace-pre-wrap">{row.answer}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
              <section aria-labelledby="request-media" className={SPLIT}>
                <h3 id="request-media" className={SUBHEAD}>
                  {t("admin.requests.request.media")}
                </h3>
                {card.media.length === 0 && card.media_pending === 0 ? (
                  <Nothing>{t("admin.requests.request.noMedia")}</Nothing>
                ) : (
                  <ul className="flex flex-col lg:gap-1">
                    {card.media.map((media, index) => (
                      <li key={index}>
                        <a
                          href={requestMediaHref(requestId, index)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className={FILE_LINK}
                        >
                          {t(`admin.requests.request.open.${media.kind}`, { number: index + 1 })}
                          <ExternalLink aria-hidden className="size-4" />
                        </a>
                      </li>
                    ))}
                    {card.media_pending > 0 ? (
                      <li className="text-sm text-panel-muted tabular-nums">
                        {t("admin.requests.request.mediaPending", { count: card.media_pending })}
                      </li>
                    ) : null}
                  </ul>
                )}
                {card.media.length > 0 ? (
                  <p className="text-xs text-panel-muted">
                    {t("admin.requests.request.filesOpenInNewTab")}
                  </p>
                ) : null}
              </section>
            </div>
          </Section>

          <Section id="quotes-title" title={t("admin.requests.quotes.title")}>
            {card.quotes.length === 0 ? (
              <Nothing>{t("admin.requests.quotes.none")}</Nothing>
            ) : (
              <ul aria-labelledby="quotes-title" className={SURFACE}>
                {card.quotes.map((quote) => (
                  <li
                    key={quote.id}
                    className={cn(
                      ROW,
                      "flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-sm",
                    )}
                  >
                    <span className="flex min-w-0 flex-col">
                      <span className="font-semibold break-words text-panel-ink">
                        {quote.pro_deleted
                          ? t("admin.deletedUser")
                          : (quote.pro_name ?? t("admin.queue.noName"))}
                      </span>
                      <span className="text-panel-muted">
                        {t("admin.requests.quotes.starts")}{" "}
                        <LocalTime iso={quote.proposed_start_at} locale={locale} />
                      </span>
                    </span>
                    <span className="flex items-center gap-3">
                      <span className="font-semibold text-panel-ink tabular-nums">
                        {formatUsd(quote.amount_cents, locale)}
                      </span>
                      <Badge tone={quote.status === "accepted" ? "success" : "neutral"}>
                        {t(`admin.requests.quotes.status.${quote.status}`)}
                      </Badge>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Section>

          <Section id="job-title" title={t("admin.requests.job.title")}>
            {card.job === null ? (
              <Nothing>{t("admin.requests.job.none")}</Nothing>
            ) : (
              <div className={PANEL}>
                <dl className={FACTS}>
                  <dt className={TERM}>{t("admin.requests.job.status")}</dt>
                  <dd className="text-panel-ink">
                    {t(`admin.requests.job.statuses.${card.job.status}`)}
                  </dd>
                  {card.job.scheduled_start_at ? (
                    <>
                      <dt className={TERM}>{t("admin.requests.job.scheduled")}</dt>
                      <dd className="text-panel-ink">
                        <LocalTime iso={card.job.scheduled_start_at} locale={locale} />
                      </dd>
                    </>
                  ) : null}
                </dl>
                <section aria-labelledby="job-history" className={SPLIT}>
                  <h3 id="job-history" className={SUBHEAD}>
                    {t("admin.requests.job.history")}
                  </h3>
                  <ol className="flex flex-col gap-1 text-sm text-panel-ink tabular-nums">
                    {card.job.events.map((event, index) => (
                      <li key={index} className="flex flex-wrap gap-x-2">
                        <LocalTime iso={event.created_at} locale={locale} />
                        <span className="font-semibold">
                          {event.to_status
                            ? t(`admin.requests.job.statuses.${event.to_status}`)
                            : event.type}
                        </span>
                        {event.by_system ? (
                          <span className="text-panel-muted">
                            {t("admin.requests.job.bySystem")}
                          </span>
                        ) : null}
                      </li>
                    ))}
                  </ol>
                </section>
              </div>
            )}
          </Section>
        </div>
      </div>
    </div>
  );
}
