import { Check, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardTitle } from "@/components/ui/card";

import { LocalTime } from "../../local-time";
import type { InboundMessage, Reply, Ticket } from "../tickets";
import { Resend, type ResendText } from "./resend";

export type ConversationText = {
  title: string;
  /** Marks a reply as the team's, next to the staff member's name. */
  team: string;
  /** A staff member with no first name to show. */
  staff: string;
  status: ResendText["status"];
  resend: Omit<ResendText, "status">;
  email: EmailText;
};

type EmailText = {
  received: string;
  /** Before the address: it is what the email says. */
  from: string;
  /** Beside the address, always. */
  unverified: string;
  /** There may be some in the mail it quotes, where the person can have typed. */
  noText: string;
  cut: string;
  files: (count: number) => string;
  /** Before the time it reached the ticket, on an email that did so late. */
  reached: string;
  /** On every email: what is left out of it, who keeps the whole of it, and for how long. */
  note: string;
};

/**
 * A message as it was typed: plain text, its line breaks kept, a long word wrapped anywhere, and
 * nothing drawn outside its box (accents stacked on a letter would cover what is around it).
 */
const BODY = "overflow-hidden rounded-md p-4 whitespace-pre-wrap wrap-anywhere xl:max-w-prose";
const WHO = "flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm";
/**
 * A stranger's name or address next to words of the panel's. Nothing is drawn outside its box, where
 * stacked accents would cover them (#921). Letters have room in it: a line is as high as the font of
 * their script asks for (Javanese: 32 px) and no less than the panel's, and the margin takes back 4 px
 * for what still reaches out of it (stacked Devanagari, the hook of a first "j"); a few rare signs
 * would need more.
 * It has to be a block or the item of a row (`flex`), since an inline box cuts nothing, with 4 px free
 * on every side: words of the panel's that are nearer would lie in it.
 */
export function Boxed({
  as: Box = "span",
  className,
  children,
}: {
  as?: "span" | "bdi";
  className: string;
  children: string;
}) {
  return (
    <Box className={`-m-1 overflow-hidden p-1 ${className}`}>
      <span className="leading-[normal]">{children}</span>
    </Box>
  );
}

/**
 * A time of the API in whole microseconds: it is in UTC, with six digits after the point or none
 * when all are zero. A Date keeps three of them: a reply sent in the same millisecond as an email
 * would stand before it, while the API says that it is answered. A number holds all six until 2255.
 */
function instant(time: string): number {
  const [, second = "", fraction = ""] = /^([^.Z]+)(?:\.(\d+))?Z$/.exec(time) ?? [];
  return Date.parse(`${second}Z`) * 1000 + Number(fraction.padEnd(6, "0"));
}

/** In the microseconds of `instant`. */
const MINUTE = 60_000_000;
/**
 * An email shows when it was received, but stands where it reached the ticket. When more than a
 * minute lies between the two (its delivery came late or was tried again), a reply the team sent
 * meanwhile is above it with a later time: a line says when it reached the ticket (#922).
 */
function late(email: InboundMessage): boolean {
  return instant(email.created_at) - instant(email.received_at) > MINUTE;
}

/**
 * The ticket's conversation (#776): the person's message as they typed it, then each reply the
 * team sent and each answer that came by email (#878), oldest first, as a list a screen reader
 * can walk (each entry is named by who wrote it, or as an email, and when). Every text here is
 * the writer's own, drawn as text: never as HTML, and with no link made of it.
 */
export function Conversation({
  ticket,
  writer,
  answerable,
  locale,
  text,
  children,
}: {
  ticket: Ticket;
  /** The person who wrote the ticket, as the card names them. */
  writer: string;
  /** False when there is no address left to answer (a deleted account, a visitor with none). */
  answerable: boolean;
  locale: string;
  text: ConversationText;
  /** Under the thread: the form that answers, or why there is none. */
  children: ReactNode;
}) {
  // By the time each reached the ticket. At the same instant the email stays last, as for the API
  // when it says that a ticket needs a reply.
  const thread = [...ticket.replies, ...ticket.inbound_messages].sort(
    (one, other) => instant(one.created_at) - instant(other.created_at),
  );

  return (
    <Card className="flex flex-col gap-4">
      <CardTitle id="ticket-conversation">{text.title}</CardTitle>
      <ol aria-labelledby="ticket-conversation" className="flex flex-col gap-4">
        <li aria-labelledby="ticket-message" className="flex flex-col gap-2">
          <p id="ticket-message" className={WHO}>
            <Boxed className="min-w-0 font-semibold wrap-anywhere">{writer}</Boxed>
            <span className="text-gray-500">
              <LocalTime iso={ticket.created_at} locale={locale} />
            </span>
          </p>
          <p className={`${BODY} bg-gray-50`}>{ticket.message}</p>
        </li>
        {thread.map((entry) =>
          "sender_email" in entry ? (
            <EmailAnswer key={entry.id} email={entry} locale={locale} text={text.email} />
          ) : (
            <TeamReply
              key={entry.id}
              ticketId={ticket.id}
              reply={entry}
              answerable={answerable}
              locale={locale}
              text={text}
            />
          ),
        )}
      </ol>
      <div className="border-t border-gray-500/20 pt-4">{children}</div>
    </Card>
  );
}

/**
 * A reply the team sent. It says what became of its email; one that was not delivered carries the
 * button that tries again, unless nobody can be answered any more (`answerable`): a try that
 * cannot work is not offered.
 */
function TeamReply({
  ticketId,
  reply,
  answerable,
  locale,
  text,
}: {
  ticketId: string;
  reply: Reply;
  answerable: boolean;
  locale: string;
  text: ConversationText;
}) {
  return (
    <li aria-labelledby={`reply-${reply.id}`} className="flex flex-col gap-2 pl-4 md:pl-10">
      <p id={`reply-${reply.id}`} className={WHO}>
        <span className="min-w-0 font-semibold wrap-anywhere">
          {reply.staff_first_name ?? text.staff}
        </span>
        <Badge variant="muted" className="shrink-0">
          {text.team}
        </Badge>
        <span className="text-gray-500">
          <LocalTime iso={reply.created_at} locale={locale} />
        </span>
      </p>
      <p className={`${BODY} border border-gray-500/30 bg-white`}>{reply.body}</p>
      {reply.email_status !== "failed" ? (
        <p className="flex items-start gap-1 text-sm text-gray-500">
          {reply.email_status === "sent" ? (
            <Check aria-hidden className="mt-0.5 size-4 shrink-0 text-green-700" />
          ) : null}
          {text.status[reply.email_status]}
        </p>
      ) : answerable ? (
        <Resend
          ticketId={ticketId}
          replyId={reply.id}
          text={{ ...text.resend, status: text.status }}
        />
      ) : (
        <p className="flex items-center gap-1 text-sm font-semibold text-danger">
          <TriangleAlert aria-hidden className="size-4 shrink-0" />
          {text.resend.failed}
        </p>
      )}
    </li>
  );
}

/**
 * An answer that came by email (#878), on the person's side of the thread. It names no author:
 * it reached the ticket through the address it was sent to, which says nothing about who wrote
 * it, so the address it claims is said to be a claim. What the panel says of the email is always
 * outside the box: that holds the email's own text and nothing else, now and then with a quote of
 * ours that could not be told apart.
 */
function EmailAnswer({
  email,
  locale,
  text,
}: {
  email: InboundMessage;
  locale: string;
  text: EmailText;
}) {
  return (
    <li aria-labelledby={`inbound-${email.id}`} className="flex flex-col gap-2">
      <div className="flex flex-col gap-1">
        <p id={`inbound-${email.id}`} className={WHO}>
          <span className="font-semibold">{text.received}</span>
          <span className="text-gray-500">
            <LocalTime iso={email.received_at} locale={locale} />
          </span>
        </p>
        <p className={`${WHO} text-gray-500`}>
          {text.from}
          {/* In a box of its own, as the body is: its accents would cross the words that shared it. */}
          <Boxed as="bdi" className="min-w-0 wrap-anywhere">
            {email.sender_email}
          </Boxed>
          <Badge variant="muted" className="shrink-0">
            {text.unverified}
          </Badge>
        </p>
      </div>
      {email.body === null ? null : (
        <blockquote dir="auto" className={`${BODY} border border-gray-500/30 bg-gray-50`}>
          {email.body}
        </blockquote>
      )}
      <div className="flex flex-col gap-1 text-sm xl:max-w-prose">
        {email.body === null ? <p>{text.noText}</p> : null}
        {email.truncated ? <p>{text.cut}</p> : null}
        {email.attachment_count > 0 ? <p>{text.files(email.attachment_count)}</p> : null}
        {/* A first page may have UTC until the browser puts the reader's own time there, and that may
            be longer. On a phone it has a line to itself, so that the note under it stays put. */}
        {late(email) ? (
          <p className="flex flex-col text-xs text-gray-500 md:block">
            {text.reached} <LocalTime iso={email.created_at} locale={locale} />
          </p>
        ) : null}
        <p className="text-xs text-gray-500">{text.note}</p>
      </div>
    </li>
  );
}
