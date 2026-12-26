import type { components } from "@jack/shared";

import type { Locale } from "@/i18n/config";

import { type HomeItem, type ShownCard, type ShownKey, type Span, spanOf } from "./home";
import type { T } from "./words";
type Category = components["schemas"]["CategorySummary"];

/*
 * The board's words, made here from the facts the API sends (#777 sends no sentence), on the
 * server and in the browser alike: `t` is i18next's or the browser's own (words.ts). Every
 * fact goes into a string that React renders as text: a name, a city or a category is never
 * markup, and a first name is shown whole (#790, Vault N3).
 */

export function categoryName(category: Category, locale: Locale): string {
  return category.names[locale] ?? category.names.en ?? category.slug;
}

/** A row's name, in the reader's language, from its card's facts (the others are null). */
export function itemTitle(key: ShownKey, item: HomeItem, t: T, locale: Locale): string {
  const { label } = item;
  const category = label.category ? categoryName(label.category, locale) : null;
  const name = label.first_name;
  switch (key) {
    case "requests_waiting":
    case "requests_unattended":
      if (category && label.city) {
        return t("admin.home.item.request.both", { category, city: label.city });
      }
      if (category) return category;
      if (label.city) return t("admin.home.item.request.city", { city: label.city });
      return t("admin.home.item.request.none");
    case "followups_due":
      return label.request_code
        ? t("admin.home.item.followup.code", { code: label.request_code })
        : t("admin.home.item.followup.none");
    case "pros_pending":
      if (name && category) return t("admin.home.item.pro.both", { name, category });
      if (name) return name;
      if (category) return t("admin.home.item.pro.category", { category });
      return t("admin.home.item.pro.none");
    case "documents_review": {
      const document = label.document_type
        ? t(`admin.pros.documentType.${label.document_type}`)
        : t("admin.home.item.document.unknown");
      return name ? t("admin.home.item.document.both", { document, name }) : document;
    }
    case "disputes_open":
      return label.request_code
        ? t("admin.home.item.dispute.code", { code: label.request_code })
        : t("admin.home.item.dispute.none");
    case "support_open":
      return label.topic
        ? t(`admin.support.topic.${label.topic}`)
        : t("admin.home.item.ticket.none");
  }
}

/** A length of time: "12 min", "3 h", "2 days". */
export function ageText(span: Span, t: T): string {
  return span.unit === "now"
    ? t("admin.home.age.now")
    : t(`admin.home.age.${span.unit}`, { count: span.count });
}

/** When a follow-up is due, from now: "Due 3 h ago", "Due in 20 min", "Due now". */
function dueText(dueAt: string, nowMs: number, t: T): string {
  const ms = Date.parse(dueAt) - nowMs;
  const span = spanOf(ms);
  if (span.unit === "now") return t("admin.home.due.now");
  return t(ms < 0 ? "admin.home.due.past" : "admin.home.due.future", { age: ageText(span, t) });
}

/**
 * The line under a row's name: how long ago it arrived, or when a follow-up is due. An unattended
 * request also says who holds it, when the API can name them.
 */
export function itemMeta(key: ShownKey, item: HomeItem, nowMs: number, t: T): string {
  if (key === "followups_due" && item.due_at) return dueText(item.due_at, nowMs, t);
  const span = spanOf(nowMs - Date.parse(item.created_at));
  const ago =
    span.unit === "now"
      ? t("admin.home.ago.now")
      : t("admin.home.ago.past", { age: ageText(span, t) });
  const name = item.label.first_name;
  return key === "requests_unattended" && name
    ? `${t("admin.home.item.request.heldBy", { name })} · ${ago}`
    : ago;
}

/**
 * The line under a card's count: how long its oldest row has waited, or, for the follow-ups,
 * how overdue the first one is (or when the next falls due). None for an empty card.
 */
export function cardLine(card: ShownCard, nowMs: number, t: T): string | null {
  if (card.count === 0 || card.oldest_at === null) return null;
  if (card.key === "followups_due") {
    const ms = Date.parse(card.oldest_at) - nowMs;
    const span = spanOf(ms);
    if (span.unit === "now") return t("admin.home.card.dueNow");
    return t(ms < 0 ? "admin.home.card.overdue" : "admin.home.card.next", {
      age: ageText(span, t),
    });
  }
  return t("admin.home.card.oldest", {
    age: ageText(spanOf(nowMs - Date.parse(card.oldest_at)), t),
  });
}

export type GreetingText = { neutral: string; morning: string; afternoon: string; evening: string };

export function greetingText(t: T, name: string): GreetingText {
  return {
    neutral: t("admin.home.greeting.neutral", { name }),
    morning: t("admin.home.greeting.morning", { name }),
    afternoon: t("admin.home.greeting.afternoon", { name }),
    evening: t("admin.home.greeting.evening", { name }),
  };
}
