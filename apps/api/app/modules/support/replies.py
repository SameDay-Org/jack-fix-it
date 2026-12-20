"""Staff answer a support ticket by email (#775).

- A reply is the staff member's own plain text, 1 to 2000 characters, stored on the ticket and
  sent to the person who wrote it: a visitor's `contact_email`, an app user's account email. The
  address is never stored on the reply. A writer who deleted their account (#97) has none: 409
  `no_recipient`, nothing stored or sent.
- The order is the point: the reply, the ticket's move to in_progress (an open ticket only: a
  closed one stays closed, and the reply is still allowed) and the audit rows are written and
  COMMITTED first; only then does the email go, so a rolled-back reply never leaves a message
  behind. The reply is stored `failed` and flipped to `sent` once the provider accepted the
  message. A provider that refuses or does not answer loses nothing: the reply stands, answered
  201 with `email_status: failed`, and POST .../resend tries again (a delivered one is 409).
- The ticket's row is locked first (as a status change does), so replies to one ticket and a
  status change run one after the other, and the limits are counted inside the lock: at most
  SUPPORT_REPLY_MAX_PER_TICKET replies per ticket, and SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF per
  staff member per rolling day (429, each with its own code). The daily count is not locked
  across tickets: two tickets answered in the same instant may pass the limit by one.
- An Idempotency-Key (a UUID, per staff member) makes a retried send answer the first reply (200,
  not 201) and send nothing; the same key from another text or another ticket is a 409. A resend
  holds the reply's lock through the send, so two clicks send once.
- The email: From the configured sender, Reply-To the SUPPORT_REPLY_TO mailbox (a setting, never
  a typed value), the subject and the topic line fixed words by topic and language, the staff text
  in the body, escaped by the layout. No id, no staff email. Each try is a new key to the provider
  (`support-ticket-reply:<reply id>:<try>`): the same try is never sent twice.
- Audit: one row per reply and one per resend, with the ticket, the reply and the outcome, never
  the text; a reply that moves the ticket writes the status change's row too.

Never logged: the body, the address. Logs carry the ids and the email status.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import violated_constraint
from app.email_layout import DEFAULT_LOCALE, SenderIdentity
from app.errors import ForbiddenError
from app.idempotency import body_fingerprint, same_body
from app.integrations.email import EmailSender, EmailUnavailableError
from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    ActorNotStaffError,
    AuditAction,
    AuditEntity,
    AuditEntityType,
)
from app.modules.support.email_copy import TICKET_REPLY, ticket_reply_email
from app.modules.support.errors import (
    NoRecipientError,
    ReplyAlreadySentError,
    ReplyIdempotencyKeyReusedError,
    ReplyNotFoundError,
    StaffReplyLimitError,
    TicketNotFoundError,
    TicketReplyLimitError,
)
from app.modules.support.models import (
    REPLY_IDEMPOTENCY_KEY_INDEX,
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketReply,
    TicketStatus,
    TicketTopic,
)
from app.modules.support.repository import SupportReplyRepository, SupportTicketRepository
from app.modules.support.schemas import SupportReplyIn, SupportReplyOut, SupportReplySentOut
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus

logger = logging.getLogger(__name__)

# The ticket's replies the detail lists, oldest first: the newest of them.
DETAIL_REPLIES_MAX: Final = 100
DAILY_WINDOW: Final = timedelta(days=1)


@dataclass(frozen=True)
class ReplyConfig:
    reply_to: str  # the support mailbox a person's answer reaches
    max_per_ticket: int
    daily_limit_per_staff: int
    sender: SenderIdentity  # the email's footer

    @classmethod
    def from_settings(cls, settings: Settings) -> "ReplyConfig":
        return cls(
            reply_to=settings.support_reply_to,
            max_per_ticket=settings.support_reply_max_per_ticket,
            daily_limit_per_staff=settings.support_reply_daily_limit_per_staff,
            sender=SenderIdentity.from_settings(settings),
        )


@dataclass(frozen=True)
class Replied:
    """What a send answers: the reply, and whether this call wrote it (False when an earlier
    call with the same Idempotency-Key did)."""

    reply: SupportReplySentOut
    created: bool


@dataclass(frozen=True)
class _Recipient:
    email: str
    locale: str
    about_account: bool  # False for a visitor's address: it may have no account


class SupportReplyService:
    def __init__(self, session: AsyncSession, config: ReplyConfig) -> None:
        self._session = session
        self._config = config
        self._tickets = SupportTicketRepository(session)
        self._replies = SupportReplyRepository(session)
        self._users = UserService(session)
        self._audit = AuditService(session)

    async def reply(
        self,
        staff: UserAccount,
        ticket_id: uuid.UUID,
        data: SupportReplyIn,
        idempotency_key: uuid.UUID | None,
        email: EmailSender,
    ) -> Replied:
        """Stores the reply, audited, commits, then sends it; see the module doc."""
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise TicketNotFoundError
        fingerprint = body_fingerprint(data)
        if idempotency_key is not None:
            earlier = await self._replies.by_idempotency_key(staff.id, idempotency_key)
            if earlier is not None:
                return await self._replay(staff, ticket, earlier, fingerprint)
        recipient = await self._recipient(ticket)
        await self._check_limits(staff, ticket)
        savepoint = await self._session.begin_nested()
        try:
            reply = await self._replies.add(
                SupportTicketReply(
                    ticket_id=ticket.id,
                    staff_user_id=staff.id,
                    body=data.body,
                    email_status=ReplyEmailStatus.FAILED,
                    send_attempts=1,
                    idempotency_key=idempotency_key,
                    idempotency_fingerprint=None if idempotency_key is None else fingerprint,
                )
            )
        except IntegrityError as error:
            await savepoint.rollback()
            if idempotency_key is None or violated_constraint(error) != REPLY_IDEMPOTENCY_KEY_INDEX:
                raise
            # A send with the same key (on another ticket) got there first: its reply is the
            # answer, or the key is being reused.
            winner = await self._replies.by_idempotency_key(staff.id, idempotency_key)
            if winner is None:  # pragma: no cover - replies are never deleted meanwhile
                raise
            return await self._replay(staff, ticket, winner, fingerprint)
        await savepoint.commit()
        status = ticket.status
        try:
            # In the reply's transaction: an audit write that fails rolls the reply back.
            if status is TicketStatus.OPEN:
                await self._tickets.set_status(ticket.id, TicketStatus.IN_PROGRESS)
                await self._audit.record_staff_action(
                    staff.id,
                    AuditAction.SUPPORT_TICKET_SET_STATUS,
                    AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
                    {"status": TicketStatus.OPEN.value},
                    {"status": TicketStatus.IN_PROGRESS.value},
                )
                status = TicketStatus.IN_PROGRESS
            await self._audit.record_staff_action(
                staff.id,
                AuditAction.SUPPORT_TICKET_REPLY,
                AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
                {},
                {"reply_id": str(reply.id)},
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None
        reply_id, topic = reply.id, ticket.topic
        await self._session.commit()
        # Only now, with the reply committed, does the email go.
        delivered = await self._deliver(
            reply_id, topic, data.body, recipient, attempt=1, email=email
        )
        if delivered:
            await self._replies.mark_sent(reply_id)
            await self._session.commit()
        logger.info(
            "support_reply_created",
            extra={
                "ticket_id": str(ticket.id),
                "reply_id": str(reply_id),
                "staff_id": str(staff.id),
                "topic": topic.value,
                "email_status": (
                    ReplyEmailStatus.SENT if delivered else ReplyEmailStatus.FAILED
                ).value,
            },
        )
        return Replied(reply=await self._sent_out(ticket.id, reply_id), created=True)

    async def resend(
        self, staff: UserAccount, ticket_id: uuid.UUID, reply_id: uuid.UUID, email: EmailSender
    ) -> SupportReplySentOut:
        """Sends a reply whose email was not delivered again, once per call: 409 for one that
        was. The reply's lock is held through the send, so two calls send once. A try that
        fails leaves it failed and answers it so (the audit row says so too)."""
        reply = await self._replies.get_for_update(reply_id)
        if reply is None or reply.ticket_id != ticket_id:
            await self._session.rollback()
            raise ReplyNotFoundError
        if reply.email_status is ReplyEmailStatus.SENT:
            await self._session.rollback()
            raise ReplyAlreadySentError
        ticket = await self._tickets.get(ticket_id)
        if ticket is None:  # pragma: no cover - a reply always has its ticket
            await self._session.rollback()
            raise TicketNotFoundError
        try:
            recipient = await self._recipient(ticket)
        except NoRecipientError:
            await self._session.rollback()
            raise
        attempt = await self._replies.next_attempt(reply.id)
        delivered = await self._deliver(
            reply.id, ticket.topic, reply.body, recipient, attempt=attempt, email=email
        )
        if delivered:
            await self._replies.mark_sent(reply.id)
        outcome = ReplyEmailStatus.SENT if delivered else ReplyEmailStatus.FAILED
        try:
            await self._audit.record_staff_action(
                staff.id,
                AuditAction.SUPPORT_TICKET_REPLY_RESEND,
                AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
                {"email_status": ReplyEmailStatus.FAILED.value},
                {"reply_id": str(reply.id), "email_status": outcome.value},
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "support_reply_resent",
            extra={
                "ticket_id": str(ticket.id),
                "reply_id": str(reply_id),
                "staff_id": str(staff.id),
                "email_status": outcome.value,
            },
        )
        return await self._sent_out(ticket.id, reply_id)

    async def of_ticket(self, ticket_id: uuid.UUID) -> list[SupportReplyOut]:
        """The ticket's latest DETAIL_REPLIES_MAX replies, oldest first."""
        return await self._outs(
            await self._replies.newest_for_ticket(ticket_id, DETAIL_REPLIES_MAX)
        )

    async def count_of(self, ticket_id: uuid.UUID) -> int:
        return await self._replies.count_for_ticket(ticket_id)

    async def counts_of(self, ticket_ids: set[uuid.UUID]) -> dict[uuid.UUID, int]:
        return await self._replies.counts_for_tickets(ticket_ids)

    async def delete_of_writer(self, user_id: uuid.UUID) -> int:
        return await self._replies.delete_of_writer(user_id)

    async def _replay(
        self,
        staff: UserAccount,
        ticket: SupportTicket,
        earlier: SupportTicketReply,
        fingerprint: str,
    ) -> Replied:
        """The reply an earlier send with the same key wrote, when the text and the ticket are
        the same; 409 when they are not. Nothing is written or sent. Logs never carry the key."""
        if earlier.ticket_id != ticket.id or not same_body(
            earlier.idempotency_fingerprint, fingerprint
        ):
            await self._session.rollback()
            logger.info("support_reply_idempotency_key_reused", extra={"staff_id": str(staff.id)})
            raise ReplyIdempotencyKeyReusedError
        await self._session.commit()  # nothing changed: only the ticket's lock goes
        logger.info(
            "support_reply_replayed",
            extra={"ticket_id": str(ticket.id), "reply_id": str(earlier.id)},
        )
        return Replied(reply=await self._sent_out(ticket.id, earlier.id), created=False)

    async def _recipient(self, ticket: SupportTicket) -> _Recipient:
        """Who the email goes to, and in what language. NoRecipientError (the transaction rolled
        back) for a writer who deleted their account."""
        if ticket.user_id is None:
            if ticket.contact_email is None:  # pragma: no cover - the table's CHECK forbids it
                await self._session.rollback()
                raise NoRecipientError
            return _Recipient(ticket.contact_email, ticket.contact_locale or DEFAULT_LOCALE, False)
        writer = await self._users.get_by_id(ticket.user_id)
        if writer is None or writer.status is UserStatus.DELETED:
            await self._session.rollback()
            raise NoRecipientError
        return _Recipient(writer.email, writer.locale, True)

    async def _check_limits(self, staff: UserAccount, ticket: SupportTicket) -> None:
        if await self._replies.count_for_ticket(ticket.id) >= self._config.max_per_ticket:
            await self._session.rollback()
            raise TicketReplyLimitError
        sent_today = await self._replies.count_by_staff_since(staff.id, DAILY_WINDOW)
        if sent_today >= self._config.daily_limit_per_staff:
            await self._session.rollback()
            raise StaffReplyLimitError

    async def _deliver(
        self,
        reply_id: uuid.UUID,
        topic: TicketTopic,
        body: str,
        recipient: _Recipient,
        *,
        attempt: int,
        email: EmailSender,
    ) -> bool:
        """One try of the email; whether the provider accepted it. A refusal is logged with the
        ids only."""
        content = ticket_reply_email(
            recipient.locale,
            topic,
            body,
            sender=self._config.sender,
            about_account=recipient.about_account,
        )
        try:
            await email.send(
                recipient.email,
                content.subject,
                content.text,
                content.html,
                idempotency_key=f"{TICKET_REPLY}:{reply_id}:{attempt}",
                reply_to=self._config.reply_to,
            )
        except EmailUnavailableError:
            logger.error(
                "support_reply_email_unavailable",
                extra={"reply_id": str(reply_id), "attempt": attempt},
            )
            return False
        return True

    async def _sent_out(self, ticket_id: uuid.UUID, reply_id: uuid.UUID) -> SupportReplySentOut:
        """The reply as it is stored now, with its ticket's status."""
        reply = await self._replies.get(reply_id)
        ticket = await self._tickets.get(ticket_id)
        if reply is None or ticket is None:  # pragma: no cover - neither is ever deleted here
            raise ReplyNotFoundError
        [out] = await self._outs([reply])
        return SupportReplySentOut(**out.model_dump(), ticket_status=ticket.status)

    async def _outs(self, replies: list[SupportTicketReply]) -> list[SupportReplyOut]:
        """The replies as the panel shows them: the author's first name and current role."""
        authors = {reply.staff_user_id for reply in replies}
        names = await self._users.first_names(authors)
        roles: dict[uuid.UUID, UserRole] = {}
        for author in authors:
            account = await self._users.get_by_id(author)
            roles[author] = UserRole.AGENT if account is None else account.role
        return [
            SupportReplyOut(
                id=reply.id,
                body=reply.body,
                staff_first_name=names.get(reply.staff_user_id),
                staff_role=roles[reply.staff_user_id],
                created_at=reply.created_at,
                email_status=reply.email_status,
            )
            for reply in replies
        ]
