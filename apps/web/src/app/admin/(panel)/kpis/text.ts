import type { TFunction } from "i18next";

import type { RangeControlText } from "./range-control";

/**
 * Words the KPI page and its loading view both write: the range control's, and a calendar day.
 * In a file of their own so the loading view draws the same control, in the same words, as the
 * page that replaces it.
 */

/** The range control's copy; `max` is the longest range in days, already formatted. */
export function controlText(t: TFunction, max: string): RangeControlText {
  return {
    label: t("admin.kpis.range.label"),
    presets: {
      7: t("admin.kpis.range.presets.7"),
      30: t("admin.kpis.range.presets.30"),
      90: t("admin.kpis.range.presets.90"),
    },
    custom: t("admin.kpis.range.custom"),
    from: t("admin.kpis.range.from"),
    to: t("admin.kpis.range.to"),
    apply: t("admin.kpis.range.apply"),
    updating: t("admin.kpis.range.updating"),
    errors: {
      missing: t("admin.kpis.range.errors.missing"),
      order: t("admin.kpis.range.errors.order"),
      length: t("admin.kpis.range.errors.length", { max }),
    },
  };
}

/** A calendar day as the reader writes it ("Nov 18, 2026"). */
export function formatDay(day: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(
    new Date(`${day}T00:00:00Z`),
  );
}
