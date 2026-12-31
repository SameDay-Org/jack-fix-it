import { ExternalLink } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";
import type { TFunction } from "i18next";

import { Badge } from "@/components/panel/badge";
import { buttonClass } from "@/components/panel/button";
import {
  BackLink,
  BADGES,
  COLUMNS,
  FACTS,
  KeyFact,
  Nothing,
  PAGE,
  PANEL,
  Section,
  SUBHEAD,
  TERM,
} from "@/components/panel/detail";
import { ErrorState } from "@/components/panel/error-state";
import { PageHeader } from "@/components/panel/page-header";
import { PanelCrumb } from "@/components/panel/shell-slots";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { ApiError, apiGet, lacksPermission } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";
import { cn } from "@/lib/utils";

import { LocalTime } from "../../local-time";
import { myPermissions } from "../../my-permissions";
import { NoAccess } from "../../no-access";
import { isUuid } from "../../support/tickets";
import { decidePro, reviewDocument } from "../actions";
import { DecisionControl, type DecisionControlText } from "../decision-control";
import {
  categoryName,
  DECISIONS,
  fileHref,
  formatDay,
  isExpired,
  PHOTO_FILE,
  type Pro,
  type ProDocument,
  proHref,
  PROS_PATH,
  REASON_MAX_LENGTH,
} from "../pros";
import { StatusBadge } from "../status-badge";
import {
  AREAS,
  DOCUMENT,
  DOCUMENT_HEAD,
  DOCUMENT_TITLE,
  DOCUMENTS,
  FACTS_BOX,
  FILE_LINK,
  SIDE,
  WORK,
} from "./frame";

/** The pro, or why there is none to show. */
async function loadPro(
  auth: RequestInit,
  proId: string,
): Promise<Pro | "not_found" | "no_access" | "error"> {
  try {
    return await apiGet("/v1/admin/pros/{pro_id}", { ...auth, params: { pro_id: proId } });
  } catch (failure) {
    if (lacksPermission(failure)) return "no_access";
    return failure instanceof ApiError && failure.status === 404 ? "not_found" : "error";
  }
}

function controlText(t: TFunction): Omit<DecisionControlText, "label" | "approve" | "reject"> {
  return {
    approveQuestion: t("admin.pros.detail.decision.approveQuestion"),
    confirmApprove: t("admin.pros.detail.decision.confirmApprove"),
    confirmReject: t("admin.pros.detail.decision.confirmReject"),
    cancel: t("admin.pros.detail.decision.cancel"),
    reasonLabel: t("admin.pros.detail.decision.reasonLabel"),
    reasonHint: t("admin.pros.detail.decision.reasonHint", { max: REASON_MAX_LENGTH }),
    saving: t("admin.pros.detail.decision.saving"),
    saved: t("admin.pros.detail.decision.saved"),
    decided: {
      approved: t("admin.pros.detail.decision.decided.approved"),
      rejected: t("admin.pros.detail.decision.decided.rejected"),
    },
    errors: {
      reason_required: t("admin.pros.detail.errors.reason_required", { max: REASON_MAX_LENGTH }),
      not_found: t("admin.pros.detail.errors.not_found"),
      already_reviewed: t("admin.pros.detail.errors.already_reviewed"),
      not_approvable: t("admin.pros.detail.errors.not_approvable"),
      pro_deleted: t("admin.pros.detail.deleted"),
      forbidden: t("admin.pros.detail.errors.forbidden"),
      unconfirmed: t("admin.pros.detail.errors.unconfirmed"),
      unavailable: t("admin.pros.detail.errors.unavailable"),
    },
  };
}

/** The pro's name, the heading that takes the focus after a decision on the pro (#463). */
const PRO_HEADING = "pro-name";

/** A current document's heading: it takes the focus after a decision on the document (#463). */
function documentHeadingId(documentId: string): string {
  return `document-${documentId}`;
}

/**
 * One document: its type, status and dates, a link that opens the file in a new tab, and the
 * review buttons while it is pending. The link is a short-lived URL the API signed for this
 * page view: it opens without a referrer, and neither the page nor the API answer is cached.
 */
function DocumentRow({
  pro,
  document,
  now,
  locale,
  t,
  reviewable,
  mayReview = false,
}: {
  pro: Pro;
  document: ProDocument;
  now: Date;
  locale: string;
  t: TFunction;
  /** A current document (its decision control and focusable heading); earlier ones are not. */
  reviewable: boolean;
  /** The reader holds `review_documents`: without it they get no buttons. */
  mayReview?: boolean;
}) {
  const type = t(`admin.pros.documentType.${document.doc_type}`);
  return (
    <li className={DOCUMENT}>
      <div className={DOCUMENT_HEAD}>
        {reviewable ? (
          <h3 id={documentHeadingId(document.id)} tabIndex={-1} className={DOCUMENT_TITLE}>
            {type}
          </h3>
        ) : (
          <span className="font-semibold break-words text-panel-ink">{type}</span>
        )}
        <StatusBadge status={document.status}>
          {t(`admin.pros.documentStatus.${document.status}`)}
        </StatusBadge>
      </div>
      <dl className={FACTS}>
        <dt className={TERM}>{t("admin.pros.detail.submitted")}</dt>
        <dd className="tabular-nums">
          <LocalTime iso={document.created_at} locale={locale} />
        </dd>
        <dt className={TERM}>{t("admin.pros.detail.expires")}</dt>
        <dd className="flex flex-wrap items-center gap-2 tabular-nums">
          {document.expires_on
            ? formatDay(document.expires_on, locale)
            : t("admin.pros.detail.noExpiry")}
          {isExpired(document.expires_on, now) ? (
            <Badge tone="warning">{t("admin.pros.detail.expired")}</Badge>
          ) : null}
        </dd>
        {document.reviewed_at ? (
          <>
            <dt className={TERM}>{t("admin.pros.detail.reviewed")}</dt>
            <dd className="tabular-nums">
              <LocalTime iso={document.reviewed_at} locale={locale} />
            </dd>
          </>
        ) : null}
        {document.rejection_reason ? (
          <>
            <dt className={TERM}>{t("admin.pros.detail.reason")}</dt>
            <dd className="break-words whitespace-pre-wrap">{document.rejection_reason}</dd>
          </>
        ) : null}
      </dl>
      <a
        href={fileHref(pro.id, document.id)}
        target="_blank"
        rel="noopener noreferrer"
        className={FILE_LINK}
      >
        {t("admin.pros.detail.viewFile", { type })}
        <ExternalLink aria-hidden className="size-4" />
      </a>
      {/* Mounted once decided too: it keeps announcing the decision and hands the focus to the
          document's heading (#463). And without the permission: the answer that says it is gone
          can bring this page along (#726). */}
      {reviewable ? (
        <DecisionControl
          action={reviewDocument.bind(null, pro.id, document.id)}
          offered={mayReview && document.status === "pending" ? DECISIONS : []}
          focusAfter={documentHeadingId(document.id)}
          text={{
            ...controlText(t),
            label: t("admin.pros.detail.reviewLabel", { type }),
            approve: t("admin.pros.detail.approveDocument"),
            reject: t("admin.pros.detail.rejectDocument"),
          }}
        />
      ) : null}
    </li>
  );
}

/**
 * One pro for review (D7.4, #41), on the frame of a record's page: the name and its status, the
 * key facts, then the documents with a preview link each and their approve and reject buttons,
 * and beside them the decision on the pro, with what an approval still needs, over the profile.
 * Reading this page is recorded by the API (it shows ID documents). An id that is not a UUID
 * never reaches the API.
 */
export default async function ProPage({ params }: { params: Promise<{ proId: string }> }) {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const { proId } = await params;
  const pro = isUuid(proId) ? await loadPro(await staffAuth(), proId) : "not_found";
  // A pro that does not exist answers 404, with its own heading (not-found.tsx, #494).
  if (pro === "not_found") notFound();
  if (pro === "no_access") return <NoAccess title={t("admin.pros.title")} t={t} />;
  // Either decision needs a permission of its own (#726); not known, both are offered as before.
  const permissions = await myPermissions();
  const mayDecide = permissions?.includes("approve_pros") ?? true;
  const mayReview = permissions?.includes("review_documents") ?? true;
  const now = new Date();

  if (pro === "error") {
    return (
      <div className={PAGE}>
        <BackLink href={PROS_PATH} label={t("admin.pros.detail.back")} />
        <ErrorState
          title={t("admin.pros.detail.loadError")}
          action={
            <Link href={proHref(proId)} className={buttonClass()}>
              {t("admin.pros.retry")}
            </Link>
          }
        />
      </div>
    );
  }

  const name = pro.pro_deleted
    ? t("admin.deletedUser")
    : (pro.legal_name ?? pro.name ?? t("admin.pros.noName"));
  // The last decision on the pro and its reason, read with the decision (or where it would be).
  const lastDecision =
    pro.reviewed_at || pro.rejection_reason ? (
      <dl className={FACTS}>
        {pro.reviewed_at ? (
          <>
            <dt className={TERM}>{t("admin.pros.detail.decided")}</dt>
            <dd className="tabular-nums">
              <LocalTime iso={pro.reviewed_at} locale={locale} />
            </dd>
          </>
        ) : null}
        {pro.rejection_reason ? (
          <>
            <dt className={TERM}>{t("admin.pros.detail.reason")}</dt>
            <dd className="break-words whitespace-pre-wrap">{pro.rejection_reason}</dd>
          </>
        ) : null}
      </dl>
    ) : null;
  return (
    <div className={PAGE}>
      <BackLink href={PROS_PATH} label={t("admin.pros.detail.back")} />
      <PanelCrumb label={name} />
      <PageHeader
        title={name}
        titleId={PRO_HEADING}
        description={
          <>
            <span data-part="badges" className={BADGES}>
              <StatusBadge status={pro.verification_status}>
                {t(`admin.pros.proStatus.${pro.verification_status}`)}
              </StatusBadge>
            </span>
            {/* The name as on the account: staff match it to the name on the ID document. */}
            <span className="mt-2 block">
              {pro.legal_name
                ? t("admin.pros.detail.legalNameHint")
                : t("admin.pros.detail.legalNameMissing")}
            </span>
          </>
        }
      />
      <dl data-part="facts" className={FACTS_BOX}>
        <KeyFact term={t("admin.pros.detail.payouts")}>
          {pro.payouts_enabled
            ? t("admin.pros.detail.payoutsEnabled")
            : t("admin.pros.detail.payoutsMissing")}
        </KeyFact>
        <KeyFact term={t("admin.pros.detail.experience")} valueClassName="tabular-nums">
          {pro.years_of_experience ?? t("admin.pros.detail.notGiven")}
        </KeyFact>
        <KeyFact term={t("admin.pros.detail.categories")} valueClassName="break-words">
          {pro.categories.length > 0
            ? pro.categories.map((category) => categoryName(category, locale)).join(", ")
            : t("admin.pros.noCategories")}
        </KeyFact>
        <KeyFact term={t("admin.pros.detail.joined")} valueClassName="tabular-nums">
          <LocalTime iso={pro.created_at} locale={locale} />
        </KeyFact>
      </dl>

      <div data-part="columns" className={COLUMNS}>
        <div data-part="work" className={WORK}>
          <Section
            id="documents-title"
            title={t("admin.pros.detail.documents")}
            description={t("admin.pros.detail.filesNote")}
          >
            <p className="text-sm text-panel-ink">
              <span className="text-panel-muted">{t("admin.pros.detail.required")}: </span>
              {pro.required_types.map((type) => t(`admin.pros.documentType.${type}`)).join(", ")}
            </p>
            {pro.missing_types.length > 0 ? (
              <p className="text-sm font-semibold text-panel-ink">
                {t("admin.pros.detail.notSubmitted")}:{" "}
                {pro.missing_types.map((type) => t(`admin.pros.documentType.${type}`)).join(", ")}
              </p>
            ) : null}
            {mayReview ||
            pro.pro_deleted ||
            !pro.documents.some(({ status }) => status === "pending") ? null : (
              <p className="text-sm text-panel-muted">{t("admin.pros.detail.cannotReview")}</p>
            )}
            {pro.documents.length > 0 ? (
              <ul className={DOCUMENTS}>
                {pro.documents.map((document) => (
                  <DocumentRow
                    key={document.id}
                    pro={pro}
                    document={document}
                    now={now}
                    locale={locale}
                    t={t}
                    reviewable={!pro.pro_deleted}
                    mayReview={mayReview}
                  />
                ))}
              </ul>
            ) : (
              <Nothing>{t("admin.pros.noDocuments")}</Nothing>
            )}
            {pro.history.length > 0 ? (
              <section aria-labelledby="pro-history" className="flex flex-col gap-2">
                <h3 id="pro-history" className={SUBHEAD}>
                  {t("admin.pros.detail.history")}
                </h3>
                <ul className={DOCUMENTS}>
                  {pro.history.map((document) => (
                    <DocumentRow
                      key={document.id}
                      pro={pro}
                      document={document}
                      now={now}
                      locale={locale}
                      t={t}
                      reviewable={false}
                    />
                  ))}
                </ul>
              </section>
            ) : null}
          </Section>

          {/* The pro's own words and photo: read with the documents, before the decision. */}
          {pro.bio || pro.photo ? (
            <Section id="pro-bio" title={t("admin.pros.detail.bio")}>
              <div className={PANEL}>
                {pro.bio ? (
                  <p className="text-sm break-words whitespace-pre-wrap text-panel-ink">
                    {pro.bio}
                  </p>
                ) : null}
                {pro.photo ? (
                  <a
                    href={fileHref(pro.id, PHOTO_FILE)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={FILE_LINK}
                  >
                    {t("admin.pros.detail.viewPhoto")}
                    <ExternalLink aria-hidden className="size-4" />
                  </a>
                ) : null}
              </div>
            </Section>
          ) : null}
        </div>

        <div data-part="side" className={SIDE}>
          {/* A deleted account (#607) has nothing left to review: no decision, no document
              buttons, whatever its documents' status says. */}
          {pro.pro_deleted ? (
            <div className={PANEL}>
              <p className="font-semibold text-panel-ink">{t("admin.pros.detail.deleted")}</p>
              {lastDecision}
            </div>
          ) : (
            <Section
              id="decision-title"
              title={t("admin.pros.detail.decision.title")}
              description={t("admin.pros.detail.decision.hint")}
            >
              <div className={PANEL}>
                {lastDecision}
                {pro.approval_blockers.length > 0 ? (
                  <section aria-labelledby="pro-blockers" className="flex flex-col gap-2">
                    <h3 id="pro-blockers" className="text-sm font-semibold text-panel-ink">
                      {t("admin.pros.detail.blockers.title")}
                    </h3>
                    <ul className="list-disc pl-5 text-sm text-panel-ink">
                      {pro.approval_blockers.map((blocker) => (
                        <li key={`${blocker.kind}:${blocker.doc_type ?? ""}`}>
                          {t(`admin.pros.detail.blockers.${blocker.kind}`, {
                            type: blocker.doc_type
                              ? t(`admin.pros.documentType.${blocker.doc_type}`)
                              : "",
                          })}
                        </li>
                      ))}
                    </ul>
                  </section>
                ) : null}
                {mayDecide ? null : (
                  <p className="text-sm text-panel-muted">
                    {t("admin.pros.detail.decision.cannot")}
                  </p>
                )}
                <DecisionControl
                  action={decidePro.bind(null, pro.id)}
                  offered={
                    mayDecide
                      ? DECISIONS.filter((decision) => decision !== pro.verification_status)
                      : []
                  }
                  focusAfter={PRO_HEADING}
                  confirmApproval
                  text={{
                    ...controlText(t),
                    label: t("admin.pros.detail.decision.title"),
                    approve: t("admin.pros.detail.decision.approve"),
                    reject: t("admin.pros.detail.decision.reject"),
                  }}
                />
              </div>
            </Section>
          )}

          <Section id="areas-title" title={t("admin.pros.detail.areas")}>
            {pro.service_areas.length > 0 ? (
              <div className={cn(PANEL, AREAS)}>
                {pro.service_areas.map((area) => (
                  <Badge key={area.id} className="tabular-nums">
                    {area.zip_code} {area.city}
                  </Badge>
                ))}
              </div>
            ) : (
              <Nothing>{t("admin.pros.detail.noAreas")}</Nothing>
            )}
          </Section>
        </div>
      </div>
    </div>
  );
}
