import { PageHeader } from "@/components/panel/page-header";
import { Skeleton, SkeletonLine, SkeletonWords } from "@/components/panel/skeleton";
import type { TFunction } from "i18next";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { requireStaff } from "@/lib/session";

import { myPermissions } from "../my-permissions";
import { businessTimeZone, metricsMaxRangeDays } from "./config";
import { AMOUNT_CARDS, CARD_KEYS, formatCount, type CardKey } from "./kpis";
import { presetDays, todayIn } from "./range";
import { RangeControl } from "./range-control";
import { controlText, formatDay } from "./text";

/** The lines the page writes under each figure when it has one (kpis.ts, `metricCards`). */
const LINES_UNDER: Record<CardKey, number> = {
  firstResponse: 2, // the median, the requests counted
  contactRate: 1,
  leadToJob: 1,
  completionRate: 1,
  customerRating: 2, // out of five, the reviews counted
  proRating: 2,
  disputeRate: 1,
  repeatRate: 1,
  gmv: 0,
  revenue: 0,
};
/** A surface in the place of a deck card: an inset ring, which takes no room as a border would. */
const SURFACE = "rounded-md bg-panel-raised ring-1 ring-panel-line ring-inset";

/**
 * One figure's card, as tall as the page's: its title and its sentence are the page's own
 * words (unseen), the figure and the lines under it are bars, and so is the question at its
 * foot. Only the figure itself waits for the data.
 */
function FigureCard({ name, t }: { name: CardKey; t: TFunction }) {
  return (
    <div data-skeleton="stat" className={`flex h-full flex-col gap-3 p-5 ${SURFACE}`}>
      <SkeletonWords className="font-bold">{t(`admin.kpis.cards.${name}.title`)}</SkeletonWords>
      <SkeletonWords className="text-sm">{t(`admin.kpis.cards.${name}.description`)}</SkeletonWords>
      <div className="flex flex-col gap-1">
        <SkeletonLine size="3xl" className="w-24" />
        {Array.from({ length: LINES_UNDER[name] }, (_, index) => (
          <SkeletonLine key={index} className="w-1/2" />
        ))}
      </div>
      <SkeletonWords className="mt-auto text-sm font-semibold">
        {t("admin.kpis.howCalculated")}
      </SkeletonWords>
    </div>
  );
}

/**
 * One chart's card, in the chart's own layout (series-chart.tsx): its title, the key of its
 * lines when it draws more than one, the room of the marked day's values (two lines of it on a
 * phone), the drawing (220 px tall, the chart's `HEIGHT`) and the keyboard hint. The words are
 * the page's, unseen, so the key and the hint wrap where the page's will.
 */
function ChartCard({ title, legend, hint }: { title: string; legend: string[]; hint: string }) {
  return (
    <div data-skeleton="chart" className={`flex flex-col gap-3 p-5 ${SURFACE}`}>
      <SkeletonWords className="font-bold">{title}</SkeletonWords>
      <div className="flex flex-col gap-3">
        {legend.length > 1 ? (
          <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
            {legend.map((label) => (
              // A line's mark (1rem) and its gap (0.5rem) come before its name.
              <SkeletonWords key={label} className="pl-6">
                {label}
              </SkeletonWords>
            ))}
          </div>
        ) : null}
        <div className="min-h-12 sm:min-h-6" />
        <Skeleton className="h-55 rounded-md" />
        <SkeletonWords className="text-xs">{hint}</SkeletonWords>
      </div>
    </div>
  );
}

/**
 * While the figures load on the way in: the page's own frame, so nothing moves when they
 * arrive. The heading and its sentence are the page's. The range control is the real one,
 * unseen and out of reach, under a gray card: it takes exactly the room it will take, at any
 * width and in either language. Then the range's sentence, the section headings, a card per
 * figure (`FigureCard`) and the two charts (`ChartCard`). An agent's have no amounts, which
 * they get only with `financial_actions` (#909), a permission no agent starts with. A change of
 * range keeps the previous figures on screen instead (the control says it is updating).
 */
export default async function KpisLoading() {
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const maxDays = metricsMaxRangeDays();
  const zone = businessTimeZone();
  const today = todayIn(zone, new Date());
  // Which range the page will show is its own business: any range writes a sentence as long.
  const days = presetDays(30, today);
  // Not known: what each role starts with.
  const amounts = (await myPermissions())?.includes("financial_actions") ?? user.role === "admin";
  const cards = CARD_KEYS.filter((name) => amounts || !AMOUNT_CARDS.includes(name));
  return (
    <div aria-busy="true" className="flex flex-col gap-6">
      <PageHeader title={t("admin.kpis.title")} description={t("admin.kpis.subtitle")} />
      <p role="status" className="sr-only">
        {t("admin.kpis.loading")}
      </p>
      <div aria-hidden inert data-part="control" className="relative">
        <div className="invisible">
          <RangeControl
            preset={null}
            from=""
            to=""
            today={today}
            maxDays={maxDays}
            text={controlText(t, formatCount(maxDays, locale))}
          />
        </div>
        <div
          className={`absolute inset-0 flex flex-col gap-4 overflow-hidden p-4 md:p-5 ${SURFACE}`}
        >
          <div className="flex flex-wrap gap-2">
            <Skeleton className="h-9 w-28 rounded-pill" />
            <Skeleton className="h-9 w-28 rounded-pill" />
            <Skeleton className="h-9 w-28 rounded-pill" />
          </div>
          <div className="flex flex-col gap-3 border-t border-panel-line pt-4">
            <SkeletonLine className="w-28" />
            <Skeleton className="h-11 w-full rounded-pill sm:w-44" />
          </div>
        </div>
      </div>
      <p data-part="summary" className="text-sm">
        <SkeletonWords>
          {t("admin.kpis.range.showing", {
            from: formatDay(days.from, locale),
            to: formatDay(days.to, locale),
          })}{" "}
          {t("admin.kpis.range.timeZone", { zone })}
        </SkeletonWords>
      </p>
      <section className="flex flex-col gap-4">
        <h2 data-part="heading" className="text-lg font-bold text-panel-ink">
          {t("admin.kpis.figures")}
        </h2>
        <ul aria-hidden className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {cards.map((name) => (
            <li key={name}>
              <FigureCard name={name} t={t} />
            </li>
          ))}
        </ul>
      </section>
      <section className="flex flex-col gap-4">
        <h2 data-part="per-day" className="text-lg font-bold text-panel-ink">
          {t("admin.kpis.series.title")}
        </h2>
        <ChartCard
          title={t("admin.kpis.series.activity")}
          legend={[t("admin.kpis.series.requestsCreated"), t("admin.kpis.series.jobsCompleted")]}
          hint={t("admin.kpis.series.keyboardHint")}
        />
        {amounts ? (
          <ChartCard
            title={t("admin.kpis.series.gmv")}
            legend={[]}
            hint={t("admin.kpis.series.keyboardHint")}
          />
        ) : null}
        {/* The table of the same days, closed. */}
        <Skeleton className="h-16 rounded-md" />
      </section>
    </div>
  );
}
