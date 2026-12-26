import { Fragment } from "react";

import { BADGE } from "@/components/panel/badge";
import { BUTTON_BOX } from "@/components/panel/button";
import {
  BackLink,
  BADGES,
  COLUMNS,
  FACTS,
  HEADER,
  HEADER_TEXT,
  KEY_FACT,
  KEY_TERM,
  PAGE,
  PANEL,
  SECTION,
  SECTION_HEAD,
  SECTION_TITLE,
  TERM,
} from "@/components/panel/detail";
import { SkeletonControl, SkeletonLine, SkeletonWords } from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";
import { cn } from "@/lib/utils";

import { PROS_PATH } from "../pros";
import { AREAS, DOCUMENT, DOCUMENT_HEAD, DOCUMENTS, FACTS_BOX, SIDE, WORK } from "./frame";

/** The key facts every pro has, in the page's order. */
const KEY_FACT_NAMES = ["payouts", "experience", "categories", "joined"] as const;
/** The facts every document has, in the page's order. */
const DOCUMENT_FACTS = ["submitted", "expires"] as const;
/** Two documents: a pro sends a photo ID and an insurance, most of the time. */
const DOCUMENTS_SHOWN = 2;
/** A few service areas' places: their number is the pro's. */
const AREAS_SHOWN = 6;
/** A button's place, holding its words unseen. */
const BUTTON = cn(BUTTON_BOX, "border-transparent");

/**
 * The pro's page while it loads (docs/design/panel.md, "A loading view is its page's frame"):
 * the back link and every heading in real words, the header, the key facts, and the two columns
 * from 1280 px with the documents on the left and the decision and the service areas on the
 * right, where the page puts them. The documents and the areas are shapes: their number is the
 * pro's.
 */
export default async function ProLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  const heading = (title: string, description?: string) => (
    <div className={SECTION_HEAD}>
      <SkeletonWords className={SECTION_TITLE}>{title}</SkeletonWords>
      {description ? <SkeletonWords className="text-sm">{description}</SkeletonWords> : null}
    </div>
  );
  return (
    <div className={PAGE} aria-busy="true">
      <BackLink href={PROS_PATH} label={t("admin.pros.detail.back")} />
      <p role="status" className="sr-only">
        {t("admin.pros.detail.loading")}
      </p>
      <div aria-hidden data-part="header" className={HEADER}>
        <div className={HEADER_TEXT}>
          {/* A name as wide as most. */}
          <SkeletonWords className="text-xl font-bold tracking-tight">
            {t("admin.pros.noName")}
          </SkeletonWords>
          <div className="max-w-prose text-sm">
            <span className={BADGES}>
              <SkeletonControl className={BADGE}>
                {t("admin.pros.proStatus.pending")}
              </SkeletonControl>
            </span>
            <SkeletonWords className="mt-2">{t("admin.pros.detail.legalNameHint")}</SkeletonWords>
          </div>
        </div>
      </div>
      <div aria-hidden data-part="facts" className={FACTS_BOX}>
        {KEY_FACT_NAMES.map((name) => (
          <div key={name} className={KEY_FACT}>
            <SkeletonWords className={KEY_TERM}>{t(`admin.pros.detail.${name}`)}</SkeletonWords>
            <div className="flex flex-col items-start">
              <SkeletonLine className="w-24" />
              {/* A time takes two lines in a phone's two columns. */}
              {name === "joined" ? <SkeletonLine className="w-12 sm:hidden" /> : null}
            </div>
          </div>
        ))}
      </div>

      <div data-part="columns" className={COLUMNS}>
        <div aria-hidden data-part="work" className={WORK}>
          <div className={SECTION}>
            {heading(t("admin.pros.detail.documents"), t("admin.pros.detail.filesNote"))}
            <SkeletonWords className="text-sm">{`${t("admin.pros.detail.required")}: `}</SkeletonWords>
            <ul className={DOCUMENTS}>
              {Array.from({ length: DOCUMENTS_SHOWN }, (_, index) => (
                <li key={index} className={DOCUMENT}>
                  <div className={DOCUMENT_HEAD}>
                    <SkeletonLine className="w-32" />
                    <SkeletonControl className={BADGE}>
                      {t("admin.pros.documentStatus.pending")}
                    </SkeletonControl>
                  </div>
                  <div className={FACTS}>
                    {DOCUMENT_FACTS.map((name) => (
                      <Fragment key={name}>
                        <SkeletonWords className={TERM}>
                          {t(`admin.pros.detail.${name}`)}
                        </SkeletonWords>
                        <SkeletonLine className="w-40" />
                      </Fragment>
                    ))}
                  </div>
                  <SkeletonLine className="w-44" />
                  <div className="flex flex-wrap gap-2">
                    <SkeletonControl className={BUTTON}>
                      {t("admin.pros.detail.approveDocument")}
                    </SkeletonControl>
                    <SkeletonControl className={BUTTON}>
                      {t("admin.pros.detail.rejectDocument")}
                    </SkeletonControl>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>

        <div aria-hidden data-part="side" className={SIDE}>
          <div className={SECTION}>
            {heading(t("admin.pros.detail.decision.title"), t("admin.pros.detail.decision.hint"))}
            <div className={PANEL}>
              <div className="flex flex-wrap gap-2">
                <SkeletonControl className={BUTTON}>
                  {t("admin.pros.detail.decision.approve")}
                </SkeletonControl>
                <SkeletonControl className={BUTTON}>
                  {t("admin.pros.detail.decision.reject")}
                </SkeletonControl>
              </div>
            </div>
          </div>
          <div className={SECTION}>
            {heading(t("admin.pros.detail.areas"))}
            <div className={cn(PANEL, AREAS)}>
              {Array.from({ length: AREAS_SHOWN }, (_, index) => (
                // Words about as wide as a ZIP and its city, held unseen.
                <SkeletonControl key={index} className={cn(BADGE, "tabular-nums")}>
                  {t("admin.pros.detail.areas")}
                </SkeletonControl>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
