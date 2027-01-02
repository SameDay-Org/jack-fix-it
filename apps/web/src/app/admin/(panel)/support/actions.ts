"use server";

import { createHash, randomUUID } from "node:crypto";

import { revalidatePath } from "next/cache";

import { ApiError, apiPatch, apiPost, refusesReader } from "@/lib/api";
import { staffActionAuth } from "@/lib/session";

import {
  isTicketStatus,
  isUuid,
  REPLY_MAX_LENGTH,
  type ReplyEmailStatus,
  type SentReply,
  type Since,
  SUPPORT_PATH,
  ticketHref,
} from "./tickets";

/** The outcomes the status control shows, each with its own i18n message. */
export type StatusError = "not_found" | "forbidden" | "unconfirmed" | "unavailable";
/**
 * `saved` once a change went through, so the control can say so; `since` is what the answer says of
 * the ticket on screen, null when it says nothing.
 */
export type StatusState = { error: StatusError | null; saved: boolean; since: Since | null };

/** The API refused it: nothing was done. With no answer, or a 5xx, it may have been (#953). */
const wasRefused = (failure: unknown): failure is ApiError =>
  failure instanceof ApiError && failure.status < 500;

/**
 * What a refusal says of the ticket on screen: when it is of who asks, or of the ticket itself
 * (404), that is not to be shown any more. Any other is about what was sent, and says nothing of it.
 * The action then has the page read again too: that also drops the pages that the browser's router
 * keeps for Back, and a ticket that the reader may still read comes with the answer.
 */
function sinceRefused(failure: unknown): Since | null {
  const gone = failure instanceof ApiError && failure.status === 404;
  return gone || refusesReader(failure) ? { denied: true } : null;
}

/** What the API says of a reply that is stored: how its email went, and the ticket's status since. */
const sinceStored = (sent: SentReply): Since => ({
  status: sent.ticket_status,
  emails: { [sent.id]: sent.email_status },
});

function errorOf(failure: unknown): StatusError {
  if (!wasRefused(failure)) return "unconfirmed";
  if (failure.status === 404) return "not_found";
  if (failure.status === 403) return "forbidden";
  return "unavailable";
}

/**
 * Moves a ticket to another status. A server action is a public endpoint, so it checks the
 * staff session itself (`staffActionAuth`: an expired access token is renewed in place, and
 * without a staff session the person goes to the login) and sends only a ticket id that is a
 * UUID and a status the API knows. The API checks the role again and records the change in
 * the audit log. Next.js checks that the action's Origin matches the host, so another site
 * cannot post this form.
 */
export async function setTicketStatus(
  ticketId: string,
  _previous: StatusState,
  form: FormData,
): Promise<StatusState> {
  const status = form.get("status");
  if (!isUuid(ticketId) || !isTicketStatus(status)) {
    return { error: "unavailable", saved: false, since: null };
  }
  const auth = await staffActionAuth();
  try {
    await apiPatch(
      "/v1/admin/support/tickets/{ticket_id}",
      { status },
      { ...auth, params: { ticket_id: ticketId } },
    );
  } catch (failure) {
    const since = sinceRefused(failure);
    // No other one reads the page again, not even an `unconfirmed` one: the same status can be set
    // again, and that shows it.
    if (since) revalidatePath(ticketHref(ticketId));
    return { error: errorOf(failure), saved: false, since };
  }
  // The page shows the ticket as the API has it now, and the list moves it to its new status.
  revalidatePath(ticketHref(ticketId));
  revalidatePath(SUPPORT_PATH);
  return { error: null, saved: true, since: { status } };
}

/** Why a reply was not stored, each with its own i18n message. */
export type ReplyError =
  | "blank"
  | "too_long"
  | "invalid"
  | "no_recipient"
  | "ticket_limit"
  | "staff_limit"
  | "daily_cap"
  | "not_found"
  | "forbidden"
  | "unavailable";

export type ReplyState = {
  error: ReplyError | null;
  /** How many replies this form has stored: it clears its text each time this goes up. */
  sent: number;
  /** What became of the email of the reply just stored; null when none was. */
  email: ReplyEmailStatus | null;
  /** That reply's id: the form says `email` only while the thread says the same of it. */
  replyId: string | null;
  /** With the text, what makes a reply's Idempotency-Key; a new one after each reply stored. */
  nonce: string;
  /** The text that was not sent: a form with no script shows it again. */
  text: string;
  /** What the answer says of the ticket on screen; null when it says nothing. */
  since: Since | null;
};

/** Why a reply's email was not sent again. */
export type ResendError =
  | "attempt_limit"
  | "already_sent"
  | "sending"
  | "unconfirmed"
  | "no_recipient"
  | "staff_limit"
  | "daily_cap"
  | "not_found"
  | "forbidden"
  | "unavailable";

/**
 * `email` is what became of the new try; null before one, and when it was refused. `since` is what
 * the answer says of the ticket on screen.
 */
export type ResendState = {
  error: ResendError | null;
  email: ReplyEmailStatus | null;
  since: Since | null;
};

/** The refusals of a resend that say what became of the email. */
const REFUSED_AS: Partial<Record<ResendError, ReplyEmailStatus>> = {
  already_sent: "sent",
  sending: "sending",
  unconfirmed: "unconfirmed",
};

/** What the API's refusals of a reply or of a resend have in common. */
function refusalOf(
  failure: unknown,
): "staff_limit" | "daily_cap" | "no_recipient" | "not_found" | "forbidden" | "unavailable" {
  if (!(failure instanceof ApiError)) return "unavailable"; // network or configuration
  if (failure.code === "staff_reply_limit") return "staff_limit";
  if (failure.code === "support_reply_daily_cap") return "daily_cap";
  if (failure.code === "no_recipient") return "no_recipient";
  if (failure.status === 404) return "not_found";
  if (failure.status === 403) return "forbidden";
  return "unavailable";
}

function replyErrorOf(failure: unknown): ReplyError {
  if (failure instanceof ApiError) {
    if (failure.code === "ticket_reply_limit") return "ticket_limit";
    if (failure.status === 422) return "invalid";
  }
  return refusalOf(failure);
}

function resendErrorOf(failure: unknown): ResendError {
  if (failure instanceof ApiError) {
    if (failure.code === "reply_attempt_limit") return "attempt_limit";
    if (failure.code === "reply_already_sent") return "already_sent";
    if (failure.code === "reply_sending") return "sending";
    if (failure.code === "reply_unconfirmed") return "unconfirmed";
  }
  return refusalOf(failure);
}

/**
 * A reply's Idempotency-Key, in the shape of a UUID (what the API takes): the same text sent
 * again from the same form is the same reply to the API, so a second click after a timeout
 * stores and emails nothing twice; another text is another reply. The form's nonce is renewed
 * with each reply stored, so the same words can be sent again on purpose.
 */
function replyKey(ticketId: string, nonce: string, body: string): string {
  const hex = createHash("sha256").update(`${ticketId}\n${nonce}\n${body}`).digest("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-8${hex.slice(13, 16)}-a${hex.slice(17, 20)}-${hex.slice(20, 32)}`;
}

/**
 * Stores a reply on a ticket and sends it by email to the person who wrote it (#776). Like
 * every action here it checks the staff session itself and sends only a ticket id that is a
 * UUID; the text goes trimmed, one to REPLY_MAX_LENGTH characters (the API checks again), and
 * is never logged. A reply the API refused comes back with its text, so the form keeps it.
 */
export async function sendReply(
  ticketId: string,
  previous: ReplyState,
  form: FormData,
): Promise<ReplyState> {
  const given = form.get("body");
  // A form posts each line break as CRLF; the field, its counter and the API's paragraphs
  // count one character for it, so the length is checked (and the key made) on LF.
  const text = typeof given === "string" ? given.replace(/\r\n?/g, "\n") : "";
  const body = text.trim();
  const sentNonce = form.get("nonce");
  const nonce = typeof sentNonce === "string" && isUuid(sentNonce) ? sentNonce : randomUUID();
  const refused = (error: ReplyError, since: Since | null = null): ReplyState => ({
    error,
    sent: previous.sent,
    email: null,
    replyId: null,
    nonce,
    text,
    since,
  });
  if (!isUuid(ticketId)) return refused("unavailable");
  if (body === "") return refused("blank");
  if (body.length > REPLY_MAX_LENGTH) return refused("too_long");
  const auth = await staffActionAuth();
  const headers = new Headers(auth.headers);
  headers.set("Idempotency-Key", replyKey(ticketId, nonce, body));
  let stored: SentReply;
  try {
    stored = await apiPost(
      "/v1/admin/support/tickets/{ticket_id}/replies",
      { body },
      { ...auth, headers, params: { ticket_id: ticketId } },
    );
  } catch (failure) {
    const error = replyErrorOf(failure);
    // No answer, or one that says nothing of the reply: it may have been stored all the same.
    // The thread is read again, so a reply that did go shows, and the same text sent again
    // is that reply to the API (its key), not a second one. Nobody left to answer (the
    // account was just deleted): read again, the page then has no form and says why.
    // One that may have been stored may have moved the ticket.
    const since = wasRefused(failure) ? sinceRefused(failure) : { status: null };
    if (since || error === "unavailable" || error === "no_recipient") {
      revalidatePath(ticketHref(ticketId));
    }
    return refused(error, since);
  }
  // The page shows the thread and the ticket's status as the API has them now (an open
  // ticket is in progress after its first reply), and the list marks the ticket as answered.
  revalidatePath(ticketHref(ticketId));
  revalidatePath(SUPPORT_PATH);
  return {
    error: null,
    sent: previous.sent + 1,
    email: stored.email_status,
    replyId: stored.id,
    nonce: randomUUID(),
    text: "",
    since: sinceStored(stored),
  };
}

/**
 * Sends the email of a reply again: a new try of one the provider refused. A reply whose
 * delivery could not be confirmed may have arrived: the API sends it again only when told that
 * a second copy is acceptable, and this action never says so (the page offers no button for
 * it: a new reply is the way on).
 */
export async function resendReply(ticketId: string, replyId: string): Promise<ResendState> {
  if (!isUuid(ticketId) || !isUuid(replyId)) {
    return { error: "unavailable", email: null, since: null };
  }
  const auth = await staffActionAuth();
  let state: ResendState;
  try {
    const sent = await apiPost(
      "/v1/admin/support/tickets/{ticket_id}/replies/{reply_id}/resend",
      undefined,
      { ...auth, params: { ticket_id: ticketId, reply_id: replyId } },
    );
    state = { error: null, email: sent.email_status, since: sinceStored(sent) };
  } catch (failure) {
    const error = resendErrorOf(failure);
    // With no answer, or a 5xx, it may have gone out. Any other refusal says nothing of the email.
    const email = wasRefused(failure) ? REFUSED_AS[error] : null;
    const told = email === undefined ? null : { emails: { [replyId]: email } };
    state = { error, email: null, since: sinceRefused(failure) ?? told };
  }
  // Refused or not, the reply's line is read again: it may have gone out meanwhile.
  revalidatePath(ticketHref(ticketId));
  return state;
}
