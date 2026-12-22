import type { components } from "@jack/shared";

export type HomeAnswer = components["schemas"]["AdminHomeOut"];
export type HomeCard = components["schemas"]["HomeCard"];
export type HomeItem = components["schemas"]["HomeItem"];
export type HomeCardKey = components["schemas"]["HomeCardKey"];
export type HomeMe = components["schemas"]["HomeMe"];

/**
 * The cards the board knows, each with the list its "See all" opens: the list whose own first
 * view holds what the card counts (the queue's new requests, the pros waiting, the open
 * disputes and tickets, the reader's follow-ups). A card the API sends and the board does not
 * know (stalled requests and waiting chats have no data yet) is left out, never an error.
 */
export const CARD_HREF = {
  requests_waiting: "/admin/queue",
  followups_due: "/admin/followups",
  pros_pending: "/admin/pros",
  documents_review: "/admin/pros",
  disputes_open: "/admin/disputes",
  support_open: "/admin/support",
} as const satisfies Partial<Record<HomeCardKey, string>>;

export type ShownKey = keyof typeof CARD_HREF;
export type ShownCard = HomeCard & { key: ShownKey };

/** The cards the board knows, in the order the API sends them (the loading view's order). */
export const SHOWN_KEYS = Object.keys(CARD_HREF) as ShownKey[];

function known(key: HomeCardKey): key is ShownKey {
  return Object.hasOwn(CARD_HREF, key);
}

/** The cards the board draws: the ones it knows that answered, in the API's order. */
export function shownCards(answer: HomeAnswer): ShownCard[] {
  return answer.cards.filter((card): card is ShownCard => card.available && known(card.key));
}

/** Whether a card the board knows did not answer this time: its source failed on this read. */
function knownMissing(answer: HomeAnswer): boolean {
  return answer.cards.some((card) => !card.available && known(card.key));
}

/**
 * What the board shows under the reader's numbers: its cards; the one all-clear when every
 * card answered and nothing waits (never when a card could not be read: what it holds is not
 * known); or the error state when no card it knows could be read.
 */
export function boardState(answer: HomeAnswer): "cards" | "all-clear" | "unreadable" {
  const cards = shownCards(answer);
  const missing = knownMissing(answer);
  if (cards.length === 0) return missing ? "unreadable" : "all-clear";
  return !missing && cards.every((card) => card.count === 0) ? "all-clear" : "cards";
}

/** Everything that waits on the board: the sum of its cards' counts. */
export function total(cards: readonly HomeCard[]): number {
  return cards.reduce((sum, card) => sum + card.count, 0);
}

/** The tab's title: the count first while something waits, so it shows in a narrow tab. */
export function documentTitle(count: number, title: string): string {
  return count > 0 ? `(${count}) ${title}` : title;
}

export type Marker = "urgent" | "new";

/**
 * A row's marker, by the API's rule (#777: urgent once it has waited longer than its card's
 * target, counted from when it falls due if it has a due time, else from when it arrived),
 * worked out here: the API's `version` does not move when time makes a row urgent, so the
 * board does not wait for the API to say so. A card with no target marks nothing.
 */
export function markerOf(item: HomeItem, card: HomeCard, nowMs: number): Marker | null {
  if (item.badge === null || card.target_seconds === null) return null;
  const since = Date.parse(item.due_at ?? item.created_at);
  return nowMs - since > card.target_seconds * 1000 ? "urgent" : "new";
}

export type Span =
  { unit: "now"; count: 0 } | { unit: "minutes" | "hours" | "days"; count: number };

/** A length of time in its largest whole unit; under a minute is "now". The sign is dropped. */
export function spanOf(ms: number): Span {
  const minutes = Math.floor(Math.abs(ms) / 60_000);
  if (minutes < 1) return { unit: "now", count: 0 };
  if (minutes < 60) return { unit: "minutes", count: minutes };
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return { unit: "hours", count: hours };
  return { unit: "days", count: Math.floor(hours / 24) };
}
