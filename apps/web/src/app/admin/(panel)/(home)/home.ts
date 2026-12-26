import type { components } from "@jack/shared";

import { DISPUTES_PATH } from "../disputes/disputes";
import { FOLLOWUPS_PATH } from "../followups/followups";
import type { SectionId } from "../nav";
import { PROS_PATH } from "../pros/pros";
import { QUEUE_PATH } from "../queue/queue";
import { SUPPORT_PATH } from "../support/tickets";

export type HomeAnswer = components["schemas"]["AdminHomeOut"];
export type HomeCard = components["schemas"]["HomeCard"];
export type HomeItem = components["schemas"]["HomeItem"];
export type HomeCardKey = components["schemas"]["HomeCardKey"];
export type HomeMe = components["schemas"]["HomeMe"];

/**
 * The cards the board knows, each with the list its "See all" opens: the list whose own first
 * view holds what the card counts (the queue's new requests, the reader's follow-ups, the pros
 * waiting, the open disputes and tickets). No list holds every document waiting (an approved
 * pro's renewal is not in the pending tab), nor the requests held by someone who can't work them
 * (#945, admins only): each of their rows opens its own page, and those cards have no "See all". A card the API sends and the board does not know (stalled requests and
 * waiting chats have no label contract yet) is not drawn, never an error.
 */
export const CARD_HREF = {
  requests_waiting: QUEUE_PATH,
  requests_unattended: null,
  followups_due: FOLLOWUPS_PATH,
  pros_pending: PROS_PATH,
  documents_review: null,
  disputes_open: DISPUTES_PATH,
  support_open: SUPPORT_PATH,
} as const satisfies Partial<Record<HomeCardKey, string | null>>;

export type ShownKey = keyof typeof CARD_HREF;

/** The cards the API gives to admins alone (#945). */
export const ADMIN_KEYS: readonly ShownKey[] = ["requests_unattended"];

export type ShownCard = HomeCard & { key: ShownKey };

/** The cards the board knows, in the order the API sends them (the loading view's order). */
export const SHOWN_KEYS = Object.keys(CARD_HREF) as ShownKey[];

function known(key: HomeCardKey): key is ShownKey {
  return Object.hasOwn(CARD_HREF, key);
}

export type Board = {
  /**
   * What shows under the reader's numbers: the cards; the one all-clear when every card the
   * board knows answered and nothing waits anywhere; the error state when none could be read.
   */
  state: "cards" | "all-clear" | "unreadable";
  /** The cards it draws: the ones it knows that answered, in the API's order. */
  cards: ShownCard[];
  /** What waits on every card that answered, drawn or not: the summary's and the tab's count. */
  waiting: number;
  /** A card the board knows could not be read: what it holds is not known. */
  partial: boolean;
};

/** The board one read gives, or the unreadable board when the read failed (null). */
export function readBoard(answer: HomeAnswer | null): Board {
  if (answer === null) return { state: "unreadable", cards: [], waiting: 0, partial: true };
  const cards = answer.cards.filter((card): card is ShownCard => card.available && known(card.key));
  const partial = answer.cards.some((card) => !card.available && known(card.key));
  const waiting = answer.cards.reduce((sum, card) => sum + (card.available ? card.count : 0), 0);
  if (cards.length === 0 && partial) return { state: "unreadable", cards, waiting, partial };
  return { state: !partial && waiting === 0 ? "all-clear" : "cards", cards, waiting, partial };
}

/**
 * The sidebar's section whose own list a card counts: what that section's badge shows while
 * the board is open. Follow-ups is not here: its badge is the layout's own, on every page (the
 * reader's follow-ups due today). Documents and unattended requests have no list of their own, so
 * no section.
 */
const CARD_SECTION = {
  requests_waiting: "queue",
  pros_pending: "pros",
  disputes_open: "disputes",
  support_open: "support",
} as const satisfies Partial<Record<ShownKey, SectionId>>;

/** A section the open board gives a badge: Home, and each one a card counts. */
export type CountedSection = "home" | (typeof CARD_SECTION)[keyof typeof CARD_SECTION];

const counted = (key: ShownKey): key is keyof typeof CARD_SECTION =>
  Object.hasOwn(CARD_SECTION, key);

/**
 * What the board gives the sidebar's badges: Home's is everything that waits (the summary's
 * and the tab's count), a section's is what its card counts. None for a section with nothing
 * waiting, or whose card did not answer; none at all from a board that could not be read.
 */
export function sectionCounts({ state, cards, waiting }: Board): [CountedSection, number][] {
  if (state === "unreadable") return [];
  const sections = cards.flatMap((card): [CountedSection, number][] =>
    counted(card.key) ? [[CARD_SECTION[card.key], card.count]] : [],
  );
  return [["home", waiting] as [CountedSection, number], ...sections].filter(
    ([, count]) => count > 0,
  );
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
  // Time only moves on: a row the API found urgent stays urgent, whatever this clock says.
  if (item.badge === "urgent") return "urgent";
  const since = Date.parse(item.due_at ?? item.created_at);
  return nowMs - since > card.target_seconds * 1000 ? "urgent" : "new";
}

/**
 * Whether a card holds a row past its target: one of the rows it shows, or one further down. A
 * card shows five rows and counts them all, and the lists that open newest first (the pros, the
 * tickets) keep their oldest row out of sight: `oldest_at` is the bound of every row it counts,
 * by the same clock as the rows' own badges (#777).
 */
export function holdsUrgent(card: HomeCard, nowMs: number): boolean {
  if (card.items.some((item) => markerOf(item, card, nowMs) === "urgent")) return true;
  return oldestOverdue(card, nowMs);
}

/**
 * Whether the card's oldest row, shown or not, has waited past the card's target: what the
 * card's head says, so a card that is first for a row further down than its five shows why.
 */
export function oldestOverdue(card: HomeCard, nowMs: number): boolean {
  if (card.target_seconds === null || card.oldest_at === null) return false;
  return nowMs - Date.parse(card.oldest_at) > card.target_seconds * 1000;
}

/**
 * The cards in the order the board wants them (#778 AC1): the ones that hold an urgent row
 * first, the API's order inside each group.
 */
export function urgentFirst<Card extends HomeCard>(cards: readonly Card[], nowMs: number): Card[] {
  const urgent = cards.filter((card) => holdsUrgent(card, nowMs));
  return [...urgent, ...cards.filter((card) => !urgent.includes(card))];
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
