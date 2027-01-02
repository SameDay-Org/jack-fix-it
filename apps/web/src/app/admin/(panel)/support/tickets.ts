import type { components } from "@jack/shared";

/** Support tickets as the panel reads them from the API ("Talk to Jack", #274). */
export type TicketStatus = components["schemas"]["TicketStatus"];
export type TicketItem = components["schemas"]["StaffSupportTicketItem"];
export type Ticket = components["schemas"]["StaffSupportTicketOut"];
/** A reply staff wrote on a ticket, and what became of its email (#776). */
export type Reply = components["schemas"]["SupportReplyOut"];
export type ReplyEmailStatus = components["schemas"]["ReplyEmailStatus"];
/** What the API answers to a reply and to a new try of its email. */
export type SentReply = components["schemas"]["SupportReplySentOut"];
/** An answer that came by email (#878): a stranger's text, from the address it claims. */
export type InboundMessage = components["schemas"]["SupportInboundMessageOut"];

/**
 * What the answers of actions said of the ticket on screen since it was read, for when it cannot be
 * read again (`KeepTicket`, #985). An action says it apart from its message, which is written for
 * the staff member: a 401 and a 429 read the same there.
 */
export type Since = {
  /** The status that the API confirmed last; null once a reply may have moved it since. */
  status?: TicketStatus | null;
  /** What became of the email of each reply, by the reply's ID; null when it may have gone out. */
  emails?: Readonly<Record<string, ReplyEmailStatus | null>>;
  /** Not to be shown until it is read again: the API refused the reader, or the ticket is gone. */
  denied?: true;
};

/** The longest reply the API takes (SupportReplyIn.body, MESSAGE_MAX_LENGTH); it checks again. */
export const REPLY_MAX_LENGTH = 2000;

/**
 * How many days the support mailbox is sure to keep an email that came in. The rule is the
 * provider's, and no API gives it: Resend keeps email data for 30 days on its Free, Pro and Scale
 * plans (resend.com/docs/knowledge-base/account-quotas-and-limits).
 */
export const MAILBOX_DAYS = 30;

export const TICKET_STATUSES = [
  "open",
  "in_progress",
  "closed",
] as const satisfies readonly TicketStatus[];

/** The list shows one status, or every ticket. */
export type TicketFilter = TicketStatus | "all";
export const TICKET_FILTERS: readonly TicketFilter[] = [...TICKET_STATUSES, "all"];

export const SUPPORT_PATH = "/admin/support";

export function isTicketStatus(value: unknown): value is TicketStatus {
  return TICKET_STATUSES.some((status) => status === value);
}

/** The list's filter from `?status=`: open tickets unless the URL names another filter. */
export function toFilter(value: string | string[] | undefined): TicketFilter {
  return TICKET_FILTERS.find((filter) => filter === value) ?? "open";
}

/** One value of a query parameter, when the URL gives exactly one. */
export function single(value: string | string[] | undefined): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A ticket id is a UUID: anything else in the URL never reaches the API. */
export function isUuid(value: string): boolean {
  return UUID.test(value);
}

export function listHref(filter: TicketFilter, cursor?: string | null): string {
  const query = new URLSearchParams();
  if (filter !== "open") query.set("status", filter);
  if (cursor) query.set("cursor", cursor);
  const text = query.toString();
  return text ? `${SUPPORT_PATH}?${text}` : SUPPORT_PATH;
}

export function ticketHref(ticketId: string): string {
  return `${SUPPORT_PATH}/${ticketId}`;
}
