import { randomUUID } from "node:crypto";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";

import { PanelCrumb } from "@/components/panel/shell-slots";
import { Badge } from "@/components/ui/badge";
import { Card, CardTitle } from "@/components/ui/card";
import { toLocale } from "@/i18n/locale";
import { getT } from "@/i18n/server";
import { ApiError, apiGet, lacksPermission, refusesReader } from "@/lib/api";
import { requireStaff, staffAuth } from "@/lib/session";

import { DropKeptPages } from "../../../kept-pages";
import { LocalTime } from "../../local-time";
import { myPermissions } from "../../my-permissions";
import { NoAccess } from "../../no-access";
import { contactLinks, requestHref } from "../../queue/queue";
import { StatusBadge } from "../status-badge";
import { isUuid, MAILBOX_DAYS, REPLY_MAX_LENGTH, SUPPORT_PATH, type Ticket } from "../tickets";
import { Boxed, Conversation } from "./conversation";
import { AsRead, KeepTicket } from "./keep-ticket";
import { ReplyForm } from "./reply-form";
import { StatusControl } from "./status-control";

const REQUEST_CODE = "font-mono font-semibold text-navy-900";
const REQUEST_LINK =
  "rounded-sm underline outline-none focus-visible:ring-2 focus-visible:ring-green-700 focus-visible:ring-offset-2";
// `flow-root`: the room of the address's box stays out of the link's own, or its focus ring would be
// drawn over the line under it. The link itself may not cut: a first "j" would lose its hook.
const EMAIL_LINK =
  "flow-root w-fit rounded-sm font-semibold text-navy-900 underline outline-none focus-visible:ring-2 focus-visible:ring-green-700 focus-visible:ring-offset-2";
/**
 * The box of a visitor's address in the middle of a sentence (#924). Like `Boxed` it draws nothing
 * outside itself, but it is a word of its line: an inline box cuts nothing, and an `inline-block` that
 * cuts is drawn higher than the words beside it. So the sentence is still one text, to copy and to a
 * screen reader. Its room is the line's own above and below (4 px, the line is higher) and 2 px of the
 * space on each side.
 */
const ADDRESS_IN_LINE =
  "-mx-0.5 inline-flex max-w-full overflow-hidden px-0.5 py-1 leading-[normal]";

/**
 * The ticket, or why there is none to show: "refused" when it is not the reader's to see, and "error"
 * when nothing is said of that (no answer, a failure of the API's own, a limit).
 */
async function loadTicket(
  auth: RequestInit,
  ticketId: string,
): Promise<Ticket | "not_found" | "no_access" | "refused" | "error"> {
  try {
    return await apiGet("/v1/admin/support/tickets/{ticket_id}", {
      ...auth,
      params: { ticket_id: ticketId },
    });
  } catch (failure) {
    if (lacksPermission(failure)) return "no_access";
    if (refusesReader(failure)) return "refused";
    return failure instanceof ApiError && failure.status === 404 ? "not_found" : "error";
  }
}

/**
 * One support ticket: who wrote it and about what, the conversation (their message, then the
 * replies the team sent by email, #776, and the answers that came back by email, #878) with the
 * form that answers them, and the status control. A visitor's ticket (the public form, #643) has
 * no account: it names the contact the visitor gave, with an email link to answer at (no phone:
 * the form asks for none), and says that nobody verified that address. An id that is not a UUID
 * never reaches the API.
 */
export default async function TicketPage({ params }: { params: Promise<{ ticketId: string }> }) {
  // Cached per request: the layout already asked the API who this is.
  const user = await requireStaff();
  const locale = toLocale(user.locale);
  const t = await getT(locale);
  const { ticketId } = await params;
  const ticket = isUuid(ticketId) ? await loadTicket(await staffAuth(), ticketId) : "not_found";
  // A ticket that does not exist answers 404, with its own heading (not-found.tsx, #494).
  if (ticket === "not_found") notFound();
  const permissions = await myPermissions();
  // A ticket that could not be read does not say whether the reader may read it: the list does.
  const barred = ticket === "error" && permissions?.includes("support_chat") === false;
  if (ticket === "no_access" || barred) {
    return <NoAccess title={t("admin.support.title")} t={t} />;
  }
  const opensRequests = permissions?.includes("manage_requests") ?? true;
  const visitor = typeof ticket !== "string" && ticket.role === "visitor";
  const email = visitor ? ticket.contact_email : null;
  const mailto = email ? contactLinks({ phone: null, email }).mailto : null;
  // Both languages end with the address: the full stop goes in its box with it, and no word may.
  const [before = "", after = ""] = t("admin.support.reply.toVisitor", {
    email: "{{email}}",
  }).split("{{email}}");
  const writer =
    typeof ticket === "string"
      ? ""
      : visitor
        ? (ticket.contact_name ?? t("admin.support.noName"))
        : ticket.user_deleted
          ? t("admin.deletedUser")
          : (ticket.user_first_name ?? t("admin.support.noName"));
  // An account's reply goes to its own email, which the ticket does not give (an answer by email
  // claims an address, and nobody verified it); a visitor's goes to the address they typed. With
  // neither there is nobody to answer.
  const noReply =
    typeof ticket === "string"
      ? null
      : ticket.user_deleted
        ? t("admin.support.reply.deleted")
        : visitor && !email
          ? t("admin.support.reply.noAddress")
          : null;
  // The same one in two branches below, so the ticket it holds outlives a read that failed. Not one
  // that was refused: that draws no KeepTicket, and a later one starts with nothing.
  const kept = `${user.id} ${ticketId}`;
  const notRead = (
    <Card role="alert">
      <p className="font-semibold text-danger">{t("admin.support.detail.loadError")}</p>
    </Card>
  );

  return (
    <div className="flex flex-col gap-6">
      <Link
        href={SUPPORT_PATH}
        className="inline-flex items-center gap-2 self-start rounded-pill text-sm font-semibold text-navy-900 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-green-700 focus-visible:ring-offset-2"
      >
        <ArrowLeft aria-hidden className="size-4" />
        {t("admin.support.detail.back")}
      </Link>
      {ticket === "refused" ? (
        <>
          <DropKeptPages />
          {notRead}
        </>
      ) : ticket === "error" ? (
        <KeepTicket key={kept} notRead={notRead} />
      ) : (
        <KeepTicket key={kept} notRead={notRead}>
          <Card className="flex flex-col gap-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <PanelCrumb label={t(`admin.support.topic.${ticket.topic}`)} />
              <h1 className="text-2xl font-bold">{t(`admin.support.topic.${ticket.topic}`)}</h1>
              <AsRead>
                <StatusBadge status={ticket.status}>
                  {t(`admin.support.status.${ticket.status}`)}
                </StatusBadge>
              </AsRead>
            </div>
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-3 text-sm">
              <dt className="text-gray-500">{t("admin.support.detail.from")}</dt>
              <dd className="flex min-w-0 flex-wrap items-center gap-2">
                {/* A name may be one unbroken word (a visitor types up to 80 characters): it
                    shrinks and wraps anywhere, and the badge keeps its size (#743). */}
                <Boxed className="min-w-0 font-semibold wrap-anywhere">{writer}</Boxed>
                <Badge variant="muted" className="shrink-0">
                  {t(`admin.support.role.${ticket.role}`)}
                </Badge>
              </dd>
              {email ? (
                <>
                  <dt className="text-gray-500">{t("admin.support.detail.email")}</dt>
                  <dd className="min-w-0">
                    {mailto ? (
                      <a href={mailto} className={EMAIL_LINK}>
                        <Boxed className="block break-all">{email}</Boxed>
                      </a>
                    ) : (
                      <Boxed className="block break-all">{email}</Boxed>
                    )}
                    {/* Anyone can type any address in the public form: it proves nothing. This line
                        begins where the room of that box ends. */}
                    <span className="mt-1 block text-xs text-gray-500">
                      {t("admin.support.detail.unverified")}
                    </span>
                  </dd>
                </>
              ) : null}
              <dt className="text-gray-500">{t("admin.support.detail.sent")}</dt>
              <dd>
                <LocalTime iso={ticket.created_at} locale={locale} />
              </dd>
              {ticket.closed_at ? (
                <AsRead>
                  <dt className="text-gray-500">{t("admin.support.detail.closed")}</dt>
                  <dd>
                    <LocalTime iso={ticket.closed_at} locale={locale} />
                  </dd>
                </AsRead>
              ) : null}
              {/* The job by its request code, a link to the request's card (#503) for who may open
                  it (#726); nothing when the API names none. Never the raw job id: staff cannot
                  act on it. */}
              {ticket.job_request_id && ticket.job_request_code ? (
                <>
                  <dt className="text-gray-500">{t("admin.support.detail.job")}</dt>
                  <dd className={REQUEST_CODE}>
                    {opensRequests ? (
                      <Link href={requestHref(ticket.job_request_id)} className={REQUEST_LINK}>
                        {ticket.job_request_code}
                      </Link>
                    ) : (
                      ticket.job_request_code
                    )}
                  </dd>
                </>
              ) : null}
              {ticket.app_version || ticket.platform ? (
                <>
                  <dt className="text-gray-500">{t("admin.support.detail.app")}</dt>
                  <dd className="break-words">
                    {[
                      ticket.app_version,
                      ticket.platform ? t(`admin.support.platform.${ticket.platform}`) : null,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </dd>
                </>
              ) : null}
            </dl>
          </Card>
          <Conversation
            ticket={ticket}
            writer={writer}
            answerable={noReply === null}
            locale={locale}
            text={{
              title: t("admin.support.conversation.title"),
              team: t("admin.support.conversation.team"),
              staff: t("admin.support.conversation.staff"),
              status: {
                sent: t("admin.support.conversation.status.sent"),
                sending: t("admin.support.conversation.status.sending"),
                unconfirmed: t("admin.support.conversation.status.unconfirmed"),
              },
              resend: {
                failed: t("admin.support.conversation.failed"),
                retry: t("admin.support.conversation.retry"),
                sending: t("admin.support.conversation.resending"),
                stillFailed: t("admin.support.conversation.stillFailed"),
                doubt: t("admin.support.detail.errors.unconfirmed"),
                errors: {
                  attempt_limit: t("admin.support.conversation.errors.attempt_limit"),
                  already_sent: t("admin.support.conversation.errors.already_sent"),
                  sending: t("admin.support.conversation.errors.sending"),
                  unconfirmed: t("admin.support.conversation.errors.unconfirmed"),
                  no_recipient: t("admin.support.conversation.errors.no_recipient"),
                  staff_limit: t("admin.support.conversation.errors.staff_limit"),
                  daily_cap: t("admin.support.conversation.errors.daily_cap"),
                  not_found: t("admin.support.conversation.errors.not_found"),
                  forbidden: t("admin.support.conversation.errors.forbidden"),
                  unavailable: t("admin.support.conversation.errors.unavailable"),
                },
              },
              email: {
                received: t("admin.support.conversation.email.received"),
                from: t("admin.support.conversation.email.from"),
                unverified: t("admin.support.conversation.email.unverified"),
                noText: t("admin.support.conversation.email.noText"),
                cut: t("admin.support.conversation.email.cut"),
                files: (count) => t("admin.support.conversation.email.files", { count }),
                reached: t("admin.support.conversation.email.reached"),
                note: t("admin.support.conversation.email.note", { days: MAILBOX_DAYS }),
              },
            }}
          >
            {noReply ? (
              <p className="text-sm text-gray-500">{noReply}</p>
            ) : (
              <ReplyForm
                ticketId={ticket.id}
                nonce={randomUUID()}
                thread={ticket.replies.map(({ id, email_status }) => ({ id, email_status }))}
                text={{
                  label: t("admin.support.reply.label"),
                  to: email ? (
                    <>
                      {before}
                      <span className={ADDRESS_IN_LINE}>{`${email}${after}`}</span>
                    </>
                  ) : (
                    t("admin.support.reply.toAccount")
                  ),
                  unverified: email ? t("admin.support.detail.unverified") : null,
                  characters: t("admin.support.reply.characters"),
                  send: t("admin.support.reply.send"),
                  sending: t("admin.support.reply.sending"),
                  closedNote:
                    ticket.status === "closed" ? t("admin.support.reply.closedNote") : null,
                  done: {
                    sent: t("admin.support.reply.done.sent"),
                    failed: t("admin.support.reply.done.failed"),
                    sending: t("admin.support.reply.done.sending"),
                    unconfirmed: t("admin.support.reply.done.unconfirmed"),
                  },
                  notDelivered: t("admin.support.reply.notDelivered"),
                  errors: {
                    blank: t("admin.support.reply.errors.blank"),
                    too_long: t("admin.support.reply.errors.too_long", { max: REPLY_MAX_LENGTH }),
                    invalid: t("admin.support.reply.errors.invalid"),
                    no_recipient: t("admin.support.reply.errors.no_recipient"),
                    ticket_limit: t("admin.support.reply.errors.ticket_limit"),
                    staff_limit: t("admin.support.reply.errors.staff_limit"),
                    daily_cap: t("admin.support.reply.errors.daily_cap"),
                    not_found: t("admin.support.reply.errors.not_found"),
                    forbidden: t("admin.support.reply.errors.forbidden"),
                    unavailable: t("admin.support.reply.errors.unavailable"),
                  },
                }}
              />
            )}
          </Conversation>
          <Card className="flex flex-col gap-4">
            <CardTitle>{t("admin.support.detail.statusLabel")}</CardTitle>
            <StatusControl
              ticketId={ticket.id}
              status={ticket.status}
              text={{
                label: t("admin.support.detail.statusLabel"),
                saving: t("admin.support.detail.saving"),
                saved: t("admin.support.detail.saved"),
                statuses: {
                  open: t("admin.support.status.open"),
                  in_progress: t("admin.support.status.in_progress"),
                  closed: t("admin.support.status.closed"),
                },
                errors: {
                  not_found: t("admin.support.detail.errors.not_found"),
                  forbidden: t("admin.support.detail.errors.forbidden"),
                  unconfirmed: t("admin.support.detail.errors.unconfirmed"),
                  unavailable: t("admin.support.detail.errors.unavailable"),
                },
              }}
            />
          </Card>
        </KeepTicket>
      )}
    </div>
  );
}
