"use client";

import { CircleCheck } from "lucide-react";
import Link from "next/link";
import { useMemo } from "react";

import { buttonClass } from "@/components/panel/button";
import { PAGE } from "@/components/panel/detail";
import { EmptyState } from "@/components/panel/empty-state";
import { ErrorState } from "@/components/panel/error-state";
import { PageHeader } from "@/components/panel/page-header";
import { PanelUpdated } from "@/components/panel/shell-slots";
import { Stat } from "@/components/panel/stat";
import type { Locale } from "@/i18n/config";

import { type NavCounts, PanelCounts } from "../nav-counts";
import { Announce } from "./announce";
import { HomeCardView } from "./card";
import { CardOrder } from "./card-order";
import { greetingText } from "./copy";
import { CARDS, NUMBERS, STAT } from "./frame";
import { Greeting } from "./greeting";
import { type Board, type HomeAnswer, readBoard, sectionCounts, urgentFirst } from "./home";
import { TitleCount } from "./title-count";
import { useBoardNow } from "./use-board-now";
import { type Reading, useLiveHome } from "./use-live-home";
import { type T, translator, type Words } from "./words";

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

/**
 * The home board, open (#778): the reader's own numbers, then one card per work area that
 * needs someone, the cards that hold an urgent row first. It is drawn on the server from the
 * board the page read, then in the browser from each board its one reader brings
 * (`useLiveHome`), so what waits stays current without the page being read again. While no
 * board could be read yet it shows the error state, and takes the board's place by itself when
 * a read succeeds; after that, a read that fails leaves the last board where it is, and the
 * top bar says "Reconnecting" where it said "Live".
 *
 * Between two reads the ages go on counting (`useBoardNow`), and a change in what waits is
 * said to a screen reader, politely and not too often (`Announce`). While it is open, the
 * sidebar's badges show its counts (`PanelCounts`): Home's total and each section's own.
 */
export function HomeBoard({
  initial,
  words,
  locale,
  title,
  name,
  homePath,
  reading,
}: {
  /** The board the page read on the server; null when it could not. */
  initial: HomeAnswer | null;
  /** The board's sentences in the reader's language (messages.ts). */
  words: Words;
  locale: Locale;
  /** The tab's own title, which what waits is added to. */
  title: string;
  /** Who is greeted. */
  name: string;
  /** This page: where "Try again" goes. */
  homePath: string;
  reading: Reading;
}) {
  const { answer, arrivedAt, failing } = useLiveHome(initial, reading);
  const t = useMemo(() => translator(words, locale), [words, locale]);
  const board = readBoard(answer);
  const { state, cards } = board;
  // The sidebar's badges, each with its sentence: from this board, never a read of their own.
  const badges = useMemo(() => {
    const counts: { -readonly [Section in keyof NavCounts]: NavCounts[Section] } = {};
    for (const [section, count] of sectionCounts(readBoard(answer))) {
      counts[section] = { count, label: t(`admin.home.nav.${section}`, { count }) };
    }
    return counts;
  }, [answer, t]);
  // Ages are counted from the board's own clock, so the server and the browser agree.
  const nowMs = useBoardNow(answer, arrivedAt);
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
      {answer ? (
        <PanelUpdated
          at={answer.generated_at}
          receivedAt={arrivedAt}
          live={failing ? "reconnecting" : "live"}
        />
      ) : null}
      <PanelCounts counts={badges} />
      <TitleCount
        title={title}
        count={answer ? board.waiting : null}
        version={answer?.version ?? null}
      />
      <PageHeader
        title={<Greeting text={greetingText(t, name)} />}
        description={summary(board, t)}
      />
      <Announce text={summary(board, t)} />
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
            <Link href={homePath} className={buttonClass()}>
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
