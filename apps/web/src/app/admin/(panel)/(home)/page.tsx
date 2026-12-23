import { CircleCheck } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { buttonClass } from "@/components/panel/button";
import { PAGE } from "@/components/panel/detail";
import { EmptyState } from "@/components/panel/empty-state";
import { ErrorState } from "@/components/panel/error-state";
import { PageHeader } from "@/components/panel/page-header";
import { PanelUpdated } from "@/components/panel/shell-slots";
import { Stat } from "@/components/panel/stat";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { apiGet } from "@/lib/api";
import { PANEL_PATH, requireStaff, staffAuth } from "@/lib/session";

import { AutoRefresh } from "../queue/auto-refresh";

import { HomeCardView } from "./card";
import { CardOrder } from "./card-order";
import { homeRefreshMs } from "./config";
import { greetingText } from "./copy";
import { CARDS, NUMBERS, STAT } from "./frame";
import { Greeting } from "./greeting";
import { type Board, type HomeAnswer, readBoard, urgentFirst } from "./home";
import { TitleCount } from "./title-count";

type T = Awaited<ReturnType<typeof getT>>;

/** The board, or null when the API cannot be read (shown as the error state). */
async function loadHome(): Promise<HomeAnswer | null> {
  // Outside the try: a sign-in that ended redirects to the sign-in page, never to the error.
  const auth = await staffAuth();
  try {
    return await apiGet("/v1/admin/home", auth);
  } catch {
    return null;
  }
}

/**
 * The line under the greeting: how many things wait; never "nothing" while a card could not be
 * read (what it holds is not known); none when the board could not be read at all.
 */
function summary({ state, waiting, partial }: Board, t: T): string | undefined {
  if (state === "unreadable") return undefined;
  if (!partial) return t("admin.home.summary", { count: waiting });
  const part = t("admin.home.partial");
  return waiting > 0 ? `${t("admin.home.summary", { count: waiting })} ${part}` : part;
}

/** The page's own title, "John Got It Operations": the server's, and what the count is added to. */
function documentTitle(t: T): string {
  return t("admin.home.documentTitle", { brand: t("brand.name") });
}

/**
 * The tab's title, "John Got It Operations". It reads no board: the panel prefetches the
 * sidebar's Home link from every page, and that prefetch makes the title, so a count here would
 * read the board on every page view (the 10 s read must be its only caller, #790 Vault N4).
 * What waits comes into the tab in the browser, from the board this page read (`TitleCount`).
 */
export async function generateMetadata(): Promise<Metadata> {
  const user = await requireStaff();
  return { title: documentTitle(await getT(toLocale(user.locale))) };
}

/**
 * The panel's home (#778): the reader's own numbers, then one card per work area that needs
 * someone, from one read of the board (#777), the cards that hold an urgent row first. Every
 * member of staff lands here; the page reads itself again every few seconds while the tab is
 * visible, less often after a failed read.
 */
export default async function PanelHome() {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  // Staff accounts are created with a first name; the email only stands in when it is missing.
  const name = user.first_name?.trim() || user.email;
  const answer = await loadHome();
  const board = readBoard(answer);
  const { state, cards } = board;
  // Ages are counted from the board's own clock, so the server and the browser agree.
  const nowMs = answer ? Date.parse(answer.generated_at) : 0;
  const me = answer?.me;
  // A number the API could not read is a dash, never a zero, and says so to a screen reader.
  const number = (value: number | null | undefined) =>
    value ?? (
      <>
        <span aria-hidden>—</span>
        <span className="sr-only">{t("admin.home.me.unknown")}</span>
      </>
    );

  return (
    <div className={PAGE}>
      <AutoRefresh everyMs={homeRefreshMs(state === "unreadable" ? "failed" : "ok")} />
      {answer && state !== "unreadable" ? <PanelUpdated at={answer.generated_at} /> : null}
      <TitleCount
        title={documentTitle(t)}
        count={state === "unreadable" ? null : board.waiting}
        version={state === "unreadable" ? null : (answer?.version ?? null)}
      />
      <PageHeader
        title={<Greeting text={greetingText(t, name)} />}
        description={summary(board, t)}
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
            <Link href={PANEL_PATH} className={buttonClass()}>
              {t("admin.home.retry")}
            </Link>
          }
        />
      ) : state === "all-clear" ? (
        <EmptyState icon={CircleCheck} title={t("admin.home.allClear.title")}>
          {t("admin.home.allClear.body")}
        </EmptyState>
      ) : (
        <CardOrder
          className={CARDS}
          cards={urgentFirst(cards, nowMs).map((card) => ({
            id: card.key,
            node: <HomeCardView card={card} nowMs={nowMs} t={t} locale={locale} />,
          }))}
        />
      )}
    </div>
  );
}
