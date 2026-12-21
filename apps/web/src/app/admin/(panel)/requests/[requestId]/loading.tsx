import { Fragment } from "react";

import { BADGE } from "@/components/panel/badge";
import { BUTTON_BOX } from "@/components/panel/button";
import { SkeletonControl, SkeletonLine, SkeletonWords } from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";
import { cn } from "@/lib/utils";

import {
  ACTIONS,
  ASIDE,
  BackLink,
  BADGES,
  COLUMNS,
  FACTS,
  HEADER,
  HEADER_TEXT,
  KEY_FACT,
  KEY_FACTS,
  KEY_TERM,
  PAGE,
  PANEL,
  PARTS,
  ROW,
  SECTION,
  SECTION_HEAD,
  SECTION_TITLE,
  SURFACE,
  TERM,
} from "./section";

/** A request's code as wide as a real one. */
const CODE = "JF-000000";
/** The key facts every request has, in the page's order. */
const KEY_FACT_NAMES = ["category", "created", "firstContact", "customerSees"] as const;
const CUSTOMER_FACTS = ["name", "phone", "email", "language", "address"] as const;
/** A button's place, holding its words unseen. */
const BUTTON = cn(BUTTON_BOX, "border-transparent");

/**
 * The request card's frame while it loads (docs/design/panel.md, "A loading view is its page's
 * frame"): the back link and every heading in real words, the header, the key facts, and the
 * two columns from 1280 px with the actions, who to call and who holds it where the card puts
 * them. The record's own parts below are shapes: their length is the request's.
 */
export default async function RequestLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  const scope = user.role === "admin" ? "all" : "mine";
  const heading = (title: string, description?: string) => (
    <div className={SECTION_HEAD}>
      <SkeletonWords className={SECTION_TITLE}>{title}</SkeletonWords>
      {description ? <SkeletonWords className="text-sm">{description}</SkeletonWords> : null}
    </div>
  );
  return (
    <div className={PAGE} aria-busy="true">
      <BackLink label={t("admin.requests.back")} />
      <p role="status" className="sr-only">
        {t("admin.requests.loading")}
      </p>
      <div aria-hidden data-part="header" className={HEADER}>
        <div className={HEADER_TEXT}>
          <SkeletonWords className="text-xl font-bold tracking-tight">{CODE}</SkeletonWords>
          <div className="max-w-prose text-sm">
            <span className={BADGES}>
              <SkeletonControl className={BADGE}>
                {t("admin.queue.status.received")}
              </SkeletonControl>
            </span>
          </div>
        </div>
      </div>
      <div aria-hidden data-part="facts" className={cn(SURFACE, KEY_FACTS)}>
        {KEY_FACT_NAMES.map((name) => (
          <div key={name} className={KEY_FACT}>
            <SkeletonWords className={KEY_TERM}>{t(`admin.requests.${name}`)}</SkeletonWords>
            <div className="flex flex-col items-start">
              {name === "firstContact" ? (
                <SkeletonControl className={BADGE}>
                  {t("admin.queue.timer.left", { time: "0:00" })}
                </SkeletonControl>
              ) : (
                <SkeletonLine className="w-28" />
              )}
              {/* A time takes two lines in a phone's two columns; where the request came from
                  is under it. */}
              {name === "created" ? (
                <>
                  <SkeletonLine className="w-12 sm:hidden" />
                  <SkeletonLine size="xs" className="w-20" />
                </>
              ) : null}
            </div>
          </div>
        ))}
      </div>

      <div data-part="columns" className={COLUMNS}>
        <div aria-hidden data-part="actions" className={cn(SECTION, ACTIONS)}>
          {heading(t("admin.requests.ops.title"))}
          <div className={PANEL}>
            <div className="flex flex-wrap gap-2">
              {/* What a new request offers an agent who may act, the queue's daily work. */}
              {[
                t("admin.requests.ops.note.open"),
                t("admin.requests.ops.contacted.press"),
                t("admin.requests.ops.classify.open"),
                t("admin.requests.ops.followup.open"),
              ].map((label) => (
                <SkeletonControl key={label} className={BUTTON}>
                  {label}
                </SkeletonControl>
              ))}
            </div>
          </div>
        </div>

        <div aria-hidden data-part="aside" className={ASIDE}>
          <div className={SECTION}>
            {heading(t("admin.requests.customer.title"))}
            <div className={PANEL}>
              <div className={FACTS}>
                {CUSTOMER_FACTS.map((name) => (
                  <Fragment key={name}>
                    <SkeletonWords className={TERM}>
                      {t(`admin.requests.customer.${name}`)}
                    </SkeletonWords>
                    <div className="flex flex-col">
                      <SkeletonLine className="w-32" />
                      {/* The street, then the city. */}
                      {name === "address" ? <SkeletonLine className="w-40" /> : null}
                    </div>
                  </Fragment>
                ))}
              </div>
              <div className="flex flex-wrap gap-2">
                <SkeletonControl className={BUTTON}>
                  {t("admin.requests.customer.call")}
                </SkeletonControl>
                <SkeletonControl className={BUTTON}>
                  {t("admin.requests.customer.text")}
                </SkeletonControl>
              </div>
            </div>
          </div>
          <div className={SECTION}>
            {heading(t("admin.requests.assignment.title"))}
            <div className={PANEL}>
              <SkeletonLine className="w-48" />
              <SkeletonControl className={BUTTON}>
                {t("admin.requests.assignment.claim")}
              </SkeletonControl>
            </div>
          </div>
        </div>

        <div aria-hidden data-part="parts" className={PARTS}>
          <div className={SECTION}>
            {heading(t("admin.requests.ops.notes.title"), t("admin.requests.ops.notes.hint"))}
            <div className={SURFACE}>
              {[0, 1].map((index) => (
                <div key={index} className={cn(ROW, "flex flex-col gap-1")}>
                  <SkeletonLine size="xs" className="w-40" />
                  <SkeletonLine className="w-4/5" />
                </div>
              ))}
            </div>
          </div>
          <div className={SECTION}>
            {heading(
              t("admin.requests.ops.followups.title"),
              t(`admin.requests.ops.followups.scope.${scope}`),
            )}
            <SkeletonLine className="w-56" />
          </div>
          <div className={SECTION}>
            {heading(t("admin.requests.request.title"))}
            <div className={PANEL}>
              <div className="flex flex-col">
                <SkeletonLine />
                <SkeletonLine className="w-3/5" />
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
