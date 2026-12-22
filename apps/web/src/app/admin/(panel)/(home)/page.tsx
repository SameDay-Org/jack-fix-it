import { CircleCheck } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { cache } from "react";

import { buttonClass } from "@/components/panel/button";
import { PAGE } from "@/components/panel/detail";
import { EmptyState } from "@/components/panel/empty-state";
import { ErrorState } from "@/components/panel/error-state";
import { PageHeader } from "@/components/panel/page-header";
import { Stat } from "@/components/panel/stat";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";

import { AutoRefresh } from "../queue/auto-refresh";

import { HomeCardView } from "./card";
import { homeRefreshMs } from "./config";
import { greetingText } from "./copy";
import { CARDS, NUMBERS, STAT } from "./frame";
import { Greeting } from "./greeting";
import { boardState, documentTitle, type HomeAnswer, shownCards, total } from "./home";

const HOME_PATH = "/admin";

/**
 * The board, or null when the API cannot be read (shown as the error state). Read once per
 * request: the tab's title and the page share it.
 */
const loadHome = cache(async (): Promise<HomeAnswer | null> => {
  // Outside the try: a sign-in that ended redirects to the sign-in page, never to the error.
  const auth = await staffAuth();
  try {
    return await apiGet("/v1/admin/home", auth);
  } catch {
    return null;
  }
});

/** "(7) John Got It Operations": what waits, in the tab, so it shows from another tab. */
export async function generateMetadata(): Promise<Metadata> {
  const user = await requireStaff();
  const t = await getT(toLocale(user.locale));
  const answer = await loadHome();
  const count = answer && boardState(answer) !== "unreadable" ? total(shownCards(answer)) : 0;
  return {
    title: documentTitle(count, t("admin.home.documentTitle", { brand: t("brand.name") })),
  };
}

/**
 * The panel's home (#778): the reader's own numbers, then one card per work area that needs
 * someone, from one read of the board (#777). Every member of staff lands here; the page reads
 * itself again every few seconds while the tab is visible, less often after a failed read.
 */
export default async function PanelHome() {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  // Staff accounts are created with a first name; the email only stands in when it is missing.
  const name = user.first_name?.trim() || user.email;
  const answer = await loadHome();
  const state = answer ? boardState(answer) : "unreadable";
  const cards = answer ? shownCards(answer) : [];
  // Ages are counted from the board's own clock, so the server and the browser agree.
  const nowMs = answer ? Date.parse(answer.generated_at) : 0;
  const me = answer?.me;
  // A number the API could not read is a dash, never a zero.
  const number = (value: number | null | undefined) => value ?? "—";

  return (
    <div className={PAGE}>
      <AutoRefresh everyMs={homeRefreshMs(state === "unreadable" ? "failed" : "ok")} />
      <PageHeader
        title={<Greeting text={greetingText(t, name)} />}
        description={
          state === "unreadable" ? undefined : t("admin.home.summary", { count: total(cards) })
        }
      />
      <section aria-labelledby="home-me">
        <h2 id="home-me" className="sr-only">
          {t("admin.home.me.title")}
        </h2>
        <div className={NUMBERS}>
          <Stat
            className={STAT}
            label={t("admin.home.me.claimed")}
            value={number(me?.claimed_open)}
            locale={locale}
          />
          <Stat
            className={STAT}
            label={t("admin.home.me.followups")}
            value={number(me?.followups_due)}
            locale={locale}
          />
          <Stat
            className={STAT}
            label={t("admin.home.me.resolved")}
            value={number(me?.resolved_today)}
            locale={locale}
          />
        </div>
      </section>
      {state === "unreadable" ? (
        <ErrorState
          title={t("admin.home.loadError")}
          action={
            <Link href={HOME_PATH} className={buttonClass()}>
              {t("admin.home.retry")}
            </Link>
          }
        />
      ) : state === "all-clear" ? (
        <EmptyState icon={CircleCheck} title={t("admin.home.allClear.title")}>
          {t("admin.home.allClear.body")}
        </EmptyState>
      ) : (
        <div className={CARDS}>
          {cards.map((card) => (
            <HomeCardView key={card.key} card={card} nowMs={nowMs} t={t} locale={locale} />
          ))}
        </div>
      )}
    </div>
  );
}
