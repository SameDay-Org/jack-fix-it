import { PAGE } from "@/components/panel/detail";
import { PageHeader } from "@/components/panel/page-header";
import {
  SkeletonLine,
  SkeletonRow,
  SkeletonStat,
  SkeletonWords,
} from "@/components/panel/skeleton";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

import { greetingText } from "./copy";
import {
  CARD,
  CARD_COUNT,
  CARD_HEAD,
  CARD_TITLE_ROW,
  CARDS,
  NUMBERS,
  SEE_ALL,
  STAT,
} from "./frame";
import { Greeting } from "./greeting";
import { ADMIN_KEYS, CARD_HREF, SHOWN_KEYS } from "./home";

/** Rows drawn in each card while the board is read: a busy card's, short of its five. */
const ROWS = 3;

/**
 * The home's frame while the API answers, in the page's own layout: the greeting (known from
 * the session), the line under it, the reader's three numbers with their labels, then the
 * cards the board knows in the API's order (an admin's own for an admin alone), each with its name,
 * "See all" and a few rows.
 * Which cards are empty, and how many rows each holds, are only known when they arrive.
 */
export default async function HomeLoading() {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  const name = user.first_name?.trim() || user.email;
  const keys = SHOWN_KEYS.filter((key) => user.role === "admin" || !ADMIN_KEYS.includes(key));
  return (
    <div aria-busy="true" className={PAGE}>
      <PageHeader
        title={<Greeting text={greetingText(t, name)} />}
        description={<SkeletonWords>{t("admin.home.summary", { count: 10 })}</SkeletonWords>}
      />
      <p role="status" className="sr-only">
        {t("admin.home.loading")}
      </p>
      <div aria-hidden className={NUMBERS}>
        <SkeletonStat className={STAT} label={t("admin.home.me.claimed")} />
        <SkeletonStat className={STAT} label={t("admin.home.me.followups")} />
        <SkeletonStat className={STAT} label={t("admin.home.me.resolved")} />
      </div>
      <div aria-hidden className={CARDS}>
        {keys.map((key) => (
          <div key={key} data-card={key} className={CARD}>
            <div className={CARD_HEAD}>
              <div className={CARD_TITLE_ROW}>
                <SkeletonWords className="min-w-0 text-sm font-semibold">
                  {t(`admin.home.card.${key}.title`)}
                </SkeletonWords>
                {CARD_HREF[key] ? (
                  <SkeletonWords className={SEE_ALL}>{t("admin.home.seeAll")}</SkeletonWords>
                ) : null}
              </div>
              <div className={CARD_COUNT}>
                <SkeletonLine size="3xl" className="w-10" />
                <SkeletonWords className="text-sm">
                  {t(`admin.home.card.${key}.unit`, { count: 10 })}
                </SkeletonWords>
              </div>
              <SkeletonLine size="xs" className="w-36" />
            </div>
            <ul className="border-t border-panel-line">
              {Array.from({ length: ROWS }, (_, row) => (
                <SkeletonRow key={row} density="compact" />
              ))}
            </ul>
          </div>
        ))}
      </div>
    </div>
  );
}
