// What the home board's tests share: a board as the API sends it (#777), built from parts.

import type { HomeAnswer, HomeCard, HomeCardKey, HomeItem } from "./home";

export const NOW = new Date("2026-12-21T15:00:00Z");

/** An instant `minutes` before NOW (after it when negative), as the API writes one. */
export function minutesAgo(minutes: number): string {
  return new Date(NOW.getTime() - minutes * 60_000).toISOString();
}

export const PLUMBING = {
  id: "c0ffee00-0000-4000-8000-000000000001",
  slug: "plumbing",
  names: { en: "Plumbing", es: "Plomería" },
};

const EMPTY_LABEL: HomeItem["label"] = {
  category: null,
  city: null,
  request_code: null,
  topic: null,
  first_name: null,
  document_type: null,
};

export function item(
  id: string,
  extra: Omit<Partial<HomeItem>, "label"> & { label?: Partial<HomeItem["label"]> } = {},
): HomeItem {
  const { label, ...rest } = extra;
  return {
    id,
    created_at: minutesAgo(5),
    due_at: null,
    href_path: `/admin/requests/${id}`,
    badge: null,
    ...rest,
    label: { ...EMPTY_LABEL, ...label },
  };
}

/** A card that answered, with `items` as its rows and, unless given, as many as its count. */
export function card(key: HomeCardKey, extra: Partial<HomeCard> = {}): HomeCard {
  const items = extra.items ?? [];
  return {
    key,
    available: true,
    count: items.length,
    oldest_at: items.length > 0 ? (items.at(-1)?.created_at ?? null) : null,
    newest_at: items.length > 0 ? (items[0]?.created_at ?? null) : null,
    target_seconds: null,
    items,
    ...extra,
  };
}

/** A card whose source could not be read: what the API sends for it. */
export function failed(key: HomeCardKey): HomeCard {
  return card(key, { available: false, count: 0 });
}

export function answer(cards: HomeCard[], me: Partial<HomeAnswer["me"]> = {}): HomeAnswer {
  return {
    generated_at: NOW.toISOString(),
    version: "v1",
    cards,
    me: { claimed_open: 2, followups_due: 1, resolved_today: 4, ...me },
  };
}

/** The board with every card the API knows and nothing waiting. */
export function quiet(): HomeAnswer {
  return answer([
    card("requests_waiting", { target_seconds: 900 }),
    failed("requests_stalled"),
    card("requests_unattended"),
    card("followups_due"),
    card("pros_pending", { target_seconds: 172_800 }),
    card("documents_review"),
    card("disputes_open", { target_seconds: 86_400 }),
    card("support_open", { target_seconds: 86_400 }),
    failed("chats_waiting"),
  ]);
}
