import { Check, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardTitle } from "@/components/ui/card";

import { LocalTime } from "../../local-time";
import type { ReplyEmailStatus, Ticket } from "../tickets";
import { Resend, type ResendText } from "./resend";

export type ConversationText = {
  title: string;
  /** Marks a reply as the team's, next to the staff member's name. */
  team: string;
  /** A staff member with no first name to show. */
  staff: string;
  status: Record<Exclude<ReplyEmailStatus, "failed">, string>;
  resend: ResendText;
};

/** A message as it was typed: plain text, its line breaks kept, a long word wrapped anywhere. */
const BODY = "rounded-md p-4 whitespace-pre-wrap wrap-anywhere xl:max-w-prose";
const WHO = "flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm";

/**
 * The ticket's conversation (#776): the person's message as they typed it, then each reply the
 * team sent, oldest first, as a list a screen reader can walk (each entry is named by who wrote
 * it and when). A reply says what became of its email; one that was not delivered carries the
 * button that tries again, unless nobody can be answered any more (`answerable`): a try that
 * cannot work is not offered. Every text here is the writer's own, drawn as text: never as HTML.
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
  return (
    <Card className="flex flex-col gap-4">
      <CardTitle id="ticket-conversation">{text.title}</CardTitle>
      <ol aria-labelledby="ticket-conversation" className="flex flex-col gap-4">
        <li aria-labelledby="ticket-message" className="flex flex-col gap-2">
          <p id="ticket-message" className={WHO}>
            <span className="min-w-0 font-semibold wrap-anywhere">{writer}</span>
            <span className="text-gray-500">
              <LocalTime iso={ticket.created_at} locale={locale} />
            </span>
          </p>
          <p className={`${BODY} bg-gray-50`}>{ticket.message}</p>
        </li>
        {ticket.replies.map((reply) => (
          <li
            key={reply.id}
            aria-labelledby={`reply-${reply.id}`}
            className="flex flex-col gap-2 pl-4 md:pl-10"
          >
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
              <Resend ticketId={ticket.id} replyId={reply.id} text={text.resend} />
            ) : (
              <p className="flex items-center gap-1 text-sm font-semibold text-danger">
                <TriangleAlert aria-hidden className="size-4 shrink-0" />
                {text.resend.failed}
              </p>
            )}
          </li>
        ))}
      </ol>
      <div className="border-t border-gray-500/20 pt-4">{children}</div>
    </Card>
  );
}
