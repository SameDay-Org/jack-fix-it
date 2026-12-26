"""Support tickets ("Talk to Jack", #274; Cesar 2026-11-07): a customer or a pro writes to the
team from the app's Help page, and the team works the tickets in the panel.

- Who writes: the app's users (customer, pro). The ticket keeps the writer's role as it was.
  Rate-limited per user (the router).
- The public form (#643): a visitor with no account, or one who cannot sign in, writes through
  POST /v1/support/public-tickets. The ticket has no user: its role is visitor and its contact
  (name, email) is stored with it. Rate-limited per visitor address and per email (the router).
  A filled honeypot answers as a create would and stores and sends nothing. After the commit a
  confirmation goes to the email ("support-ticket-received", support.email_copy): fixed words
  only, nothing the visitor typed. A send that fails is logged and the ticket stands.
- A create may carry an Idempotency-Key (#380), a UUID the app makes once per draft. Within
  SUPPORT_TICKET_IDEMPOTENCY_WINDOW_SECONDS a repeat of the writer's key answers the ticket it
  made (200, not 201) and writes nothing; the same key with another body is a 409. Two creates
  racing with one key write one ticket: the unique index makes the second wait for the first,
  then answer its ticket. Keys are per user. The body's fingerprint is a hash: the message is
  never stored a second time in clear.
- The message is stored as typed, not redacted: the writer may need to give a phone or an email
  to be reached. It leaves the API in a ticket's detail alone, the staff's and the writer's own
  (#783): no list carries it, and no other user ever sees a ticket.
- The writer reads the team's answers in the app (#783): their list says how many there are,
  when the newest came and whether one is unread; the detail carries them. Their read position
  is the time of the newest answer they marked (`user_last_read_reply_at`), moved forward only.
  A mark names the answer the app showed last, never "now", so one that commits meanwhile
  stays unread. Another user's ticket is a 404, as one that does not exist. The person's own
  answers by email (#878) are not in it: nothing proves who wrote them.
- `job_id`: only a job the writer takes part in (its customer or its pro, JobPartiesReader).
  Any other job, and an unknown one, is a 422 with one body, so the answer never tells whether
  a job exists.
- Staff (agent, admin) list every ticket, newest first, by status; read one; and change its
  status. Any status may follow any other (a closed ticket can be reopened). A change locks
  the ticket row, writes the status and closed_at in one UPDATE (the repository's: like every
  status column, it is never assigned on the model), writes one audit_log row (the actor,
  before and after) in the same transaction, and commits both: a failed audit write changes
  nothing. The same status again changes nothing and writes nothing. `closed_at` is set while
  the ticket is closed.
- Staff reply to a ticket by email (#775, replies.py): the detail lists the replies and the list
  carries each ticket's reply count. A visitor's page language is kept on the ticket
  (`contact_locale`) for the reply.
- Lists: newest first by (created_at, id), with a cursor.

Never logged: the message, the writer's name or the app version, nor a visitor's name or
email. Logs carry ids, the role, the topic and statuses.
"""

import base64
import binascii
import logging
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import Select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.board import Board
from app.config import Settings
from app.db import violated_constraint
from app.email_layout import SenderIdentity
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
from app.modules.jobs.service import JobPartiesReader
from app.modules.pros.service import ProService
from app.modules.requests.service import CustomerRequestReader
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import Permission
from app.modules.support.email_copy import TICKET_RECEIVED, ticket_received_email
from app.modules.support.errors import (
    IdempotencyKeyReusedError,
    InvalidSupportReplyError,
    InvalidTicketInputError,
    InvalidTicketJobError,
    TicketNotFoundError,
)
from app.modules.support.models import (
    IDEMPOTENCY_KEY_INDEX,
    SupportTicket,
    TicketRole,
)
from app.modules.support.models import TicketStatus as TicketStatus
from app.modules.support.models import TicketTopic as TicketTopic
from app.modules.support.replies import ReplyConfig, SupportReplyService
from app.modules.support.repository import (
    Before,
    InboundStats,
    JobRequest,
    ReplyStats,
    SupportInboundRepository,
    SupportTicketRepository,
)
from app.modules.support.repository import OpenTicket as OpenTicket
from app.modules.support.repository import TicketSubject as TicketSubject
from app.modules.support.schemas import (
    MySupportTicketDetailOut,
    MySupportTicketOut,
    MySupportTicketPage,
    PublicSupportTicketIn,
    StaffSupportTicketItem,
    StaffSupportTicketOut,
    StaffSupportTicketPage,
    SupportInboundMessageOut,
    SupportTicketCreatedOut,
    SupportTicketIn,
    SupportTicketReadOut,
)
from app.modules.users.service import UserService
from app.modules.users.types import PartyNames, UserAccount, UserRole
from app.rate_limit import RateLimiter, RateLimitUnavailableError, hit_closed

logger = logging.getLogger(__name__)

# The writer's role on the ticket; agents and admins write none.
_WRITER_ROLES = {UserRole.CUSTOMER: TicketRole.CUSTOMER, UserRole.PRO: TicketRole.PRO}


@dataclass(frozen=True)
class SupportConfig:
    list_default_limit: int
    list_max_limit: int
    idempotency_window_seconds: int
    sender: SenderIdentity  # the confirmation email's footer (#643, #92)
    replies: ReplyConfig  # staff replies by email (#775)

    @classmethod
    def from_settings(cls, settings: Settings) -> "SupportConfig":
        return cls(
            list_default_limit=settings.request_list_default_limit,
            list_max_limit=settings.request_list_max_limit,
            idempotency_window_seconds=settings.support_ticket_idempotency_window_seconds,
            sender=SenderIdentity.from_settings(settings),
            replies=ReplyConfig.from_settings(settings),
        )


# The ticket's email answers the detail lists, oldest first: the newest of them (#878).
DETAIL_INBOUND_MAX: Final = 100
# The windows of the public form's confirmation caps (SUPPORT_PUBLIC_CONFIRMATION_HOURLY_CAP and
# _DAILY_CAP).
CONFIRMATION_HOUR_SECONDS: Final = 3_600
CONFIRMATION_DAY_SECONDS: Final = 86_400


@dataclass(frozen=True)
class ConfirmationCap:
    """One window of the confirmation budget: its name (logged), its counter's scope, its
    length and how many emails it allows."""

    name: str
    scope: str
    limit: int
    window_seconds: int


@dataclass(frozen=True)
class ConfirmationBudget:
    """How many confirmation emails the public form may send per window across all visitors
    (#714, #753): one shared counter per window, taken after the ticket is stored. Past a cap
    the ticket stays and no email goes out."""

    limiter: RateLimiter
    caps: tuple[ConfirmationCap, ...]
    timeout_seconds: float

    async def take(self) -> str | None:
        """One slot per cap for one email, the shortest window first. None when the email may
        go; otherwise the name of the window that refused it, because its cap is reached or
        cannot be counted (fails closed: no email is sent without a count).

        A longer window is not counted once a shorter one refused, so the day's counter only
        holds emails the hour let through."""
        for cap in self.caps:
            try:
                result = await hit_closed(
                    self.limiter,
                    cap.scope,
                    "all",
                    limit=cap.limit,
                    window_seconds=cap.window_seconds,
                    timeout_seconds=self.timeout_seconds,
                )
            except RateLimitUnavailableError:
                return cap.name
            if not result.allowed:
                return cap.name
        return None


@dataclass(frozen=True)
class CreatedTicket:
    """What a create answers: the ticket, and whether this call wrote it (False when an
    earlier create with the same Idempotency-Key did)."""

    ticket: SupportTicketCreatedOut
    created: bool


@dataclass(frozen=True)
class _Idempotency:
    key: uuid.UUID
    fingerprint: str


class SupportTicketService:
    def __init__(self, session: AsyncSession, config: SupportConfig) -> None:
        self._session = session
        self._config = config
        self._tickets = SupportTicketRepository(session)
        self._replies = SupportReplyService(session, config.replies)
        self._inbound = SupportInboundRepository(session)
        self._jobs = JobPartiesReader(session, ProService(session))
        self._users = UserService(session)
        self._permissions = AgentPermissions(session)
        self._audit = AuditService(session)

    @staticmethod
    def open_job_ids() -> Select[uuid.UUID | None]:
        """The jobs a ticket still open or in progress is about, as a statement: the
        operations queue counts their requests as problems (#81)."""
        return SupportTicketRepository.open_job_ids()

    async def is_retry(self, user: UserAccount, key: uuid.UUID) -> bool:
        """Whether `key` made one of the user's tickets within the window: a create with it
        then writes nothing, whatever its body (a retry, or a 409)."""
        found = await self._tickets.by_idempotency_key(
            user.id, key, window_seconds=self._config.idempotency_window_seconds
        )
        return found is not None and found.fresh

    async def create(
        self, user: UserAccount, data: SupportTicketIn, idempotency_key: uuid.UUID | None = None
    ) -> CreatedTicket:
        """Stores the ticket, open, and commits. Without a key, every call writes a ticket.
        With one, a ticket the user wrote with it within the window is answered before
        anything else is checked, and nothing is written: that same ticket with its current
        status, never a stored copy of the first answer."""
        role = _WRITER_ROLES.get(user.role)
        if role is None:  # the route takes customers and pros only
            raise ForbiddenError
        idempotency = (
            None
            if idempotency_key is None
            else _Idempotency(key=idempotency_key, fingerprint=_fingerprint(data))
        )
        expired: SupportTicket | None = None
        if idempotency is not None:
            earlier = await self._tickets.by_idempotency_key(
                user.id, idempotency.key, window_seconds=self._config.idempotency_window_seconds
            )
            if earlier is not None:
                if earlier.fresh:
                    return _replay(user, earlier.ticket, idempotency.fingerprint)
                expired = earlier.ticket
        # One statement scoped to the caller: a job of others costs what an unknown id costs.
        if data.job_id is not None and await self._jobs.parties_for(user.id, data.job_id) is None:
            raise InvalidTicketJobError
        savepoint = await self._session.begin_nested()
        try:
            if expired is not None:
                # The key's ticket is older than the window: the key no longer answers with it,
                # and the unique index would refuse it to the new ticket.
                await self._tickets.release_idempotency_key(expired)
            ticket = await self._tickets.add(
                SupportTicket(
                    user_id=user.id,
                    role=role,
                    topic=data.topic,
                    message=data.message,
                    job_id=data.job_id,
                    app_version=data.app_version,
                    platform=data.platform,
                    idempotency_key=idempotency and idempotency.key,
                    idempotency_fingerprint=idempotency and idempotency.fingerprint,
                )
            )
        except IntegrityError as error:
            await savepoint.rollback()
            if idempotency is None or violated_constraint(error) != IDEMPOTENCY_KEY_INDEX:
                raise
            # A create with the same key got there first: the index held this insert until
            # that one committed. Its ticket is the answer, whatever its age (it is new).
            winner = await self._tickets.by_idempotency_key(
                user.id, idempotency.key, window_seconds=self._config.idempotency_window_seconds
            )
            if winner is None:  # pragma: no cover - tickets are never deleted
                raise
            return _replay(user, winner.ticket, idempotency.fingerprint)
        await savepoint.commit()
        await self._session.commit()
        logger.info(
            "support_ticket_created",
            extra={
                "ticket_id": str(ticket.id),
                "user_id": str(user.id),
                "role": role.value,
                "topic": ticket.topic.value,
                "job_id": str(ticket.job_id) if ticket.job_id else None,
            },
        )
        return CreatedTicket(ticket=_created_out(ticket), created=True)

    async def create_public(
        self, data: PublicSupportTicketIn, email: EmailSender, budget: ConfirmationBudget
    ) -> SupportTicketCreatedOut:
        """A visitor's ticket from the public form (#643), committed, then its confirmation
        email unless the hourly or the daily cap across all visitors is reached (#714, #753: the
        ticket stays, no email goes, a warning with the ticket id, the window and no address is
        logged); see the module doc. Answers what an app user's create answers: never the
        message or the email."""
        if data.website:
            # A bot filled what people never see: the same answer, nothing stored or sent.
            logger.info("support_public_ticket_honeypot")
            return SupportTicketCreatedOut(
                id=uuid.uuid4(), status=TicketStatus.OPEN, created_at=datetime.now(UTC)
            )
        ticket = await self._tickets.add(
            SupportTicket(
                user_id=None,
                role=TicketRole.VISITOR,
                topic=data.topic,
                message=data.message,
                contact_name=data.name,
                contact_email=data.email,
                contact_locale=data.locale,
            )
        )
        await self._session.commit()
        logger.info(
            "support_ticket_created",
            extra={
                "ticket_id": str(ticket.id),
                "role": TicketRole.VISITOR.value,
                "topic": ticket.topic.value,
            },
        )
        refused_by = await budget.take()
        if refused_by is not None:
            logger.warning(
                "support_confirmation_cap_reached",
                extra={"ticket_id": str(ticket.id), "window": refused_by},
            )
            return _created_out(ticket)
        content = ticket_received_email(data.locale, sender=self._config.sender)
        try:
            # One email per ticket, however many times the provider is asked.
            await email.send(
                data.email,
                content.subject,
                content.text,
                content.html,
                idempotency_key=f"{TICKET_RECEIVED}:{ticket.id}",
            )
        except EmailUnavailableError:
            logger.error(
                "support_ticket_confirmation_unavailable", extra={"ticket_id": str(ticket.id)}
            )
        return _created_out(ticket)

    async def mine(
        self, user: UserAccount, *, limit: int | None, cursor: str | None
    ) -> MySupportTicketPage:
        """The caller's own tickets, newest first, each with its answers counted and whether
        one is unread. Never the message or an answer: no list carries them."""
        before = _decode_cursor(cursor) if cursor else None
        size = self._size(limit)
        rows = await self._tickets.page_of_user(user.id, limit=size + 1, before=before)
        page, more = rows[:size], len(rows) > size
        replies = await self._replies.stats_of({ticket.id for ticket in page})
        return MySupportTicketPage(
            items=[_my_item(ticket, replies.get(ticket.id)) for ticket in page],
            next_cursor=_encode_cursor(page[-1]) if more and page else None,
        )

    async def my_ticket(self, user: UserAccount, ticket_id: uuid.UUID) -> MySupportTicketDetailOut:
        """One of the caller's own tickets, with their message and the team's answers (#783).
        404 for anybody else's, as for one that does not exist."""
        ticket = await self._tickets.get_of_user(ticket_id, user.id)
        if ticket is None:
            raise TicketNotFoundError
        # The answers, then their count: one that commits in between is counted and unread but
        # not listed, so the app reads again. The other way round it would show it as read.
        answers = await self._replies.for_writer(ticket.id)
        replies = await self._replies.stats_of({ticket.id})
        return MySupportTicketDetailOut(
            **_my_item(ticket, replies.get(ticket.id)).model_dump(),
            message=ticket.message,
            replies=answers,
        )

    async def mark_read(
        self, user: UserAccount, ticket_id: uuid.UUID, up_to: uuid.UUID
    ) -> SupportTicketReadOut:
        """Moves the caller's read position on their ticket to the reply `up_to` when it is
        newer, and commits; whether an answer is unread after that (#783). 404 for a ticket that
        is not theirs, 422 for a reply that is not on it."""
        if await self._tickets.get_of_user(ticket_id, user.id) is None:
            raise TicketNotFoundError
        read_at = await self._replies.written_at(ticket_id, up_to)
        if read_at is None:
            raise InvalidSupportReplyError
        await self._tickets.move_read(ticket_id, user.id, read_at)
        await self._session.commit()
        # Read again: another device may have moved it further, and the team may have answered.
        ticket = await self._tickets.get_of_user(ticket_id, user.id)
        if ticket is None:  # pragma: no cover - a ticket is never deleted
            raise TicketNotFoundError
        replies = await self._replies.stats_of({ticket_id})
        return SupportTicketReadOut(
            has_unread_reply=_has_unread_reply(ticket, replies.get(ticket_id))
        )

    async def staff_list(
        self, *, status: TicketStatus | None, limit: int | None, cursor: str | None
    ) -> StaffSupportTicketPage:
        """Every ticket for the BDC and admins, newest first: one status, or all of them. Never
        the message: the detail carries it."""
        before = _decode_cursor(cursor) if cursor else None
        size = self._size(limit)
        rows = await self._tickets.page(status=status, limit=size + 1, before=before)
        page, more = rows[:size], len(rows) > size
        names = await self._users.first_names(_writers(page))
        requests = await self._job_requests(page)
        ids = {ticket.id for ticket in page}
        replies = await self._replies.counts_of(ids)
        inbound = await self._inbound.stats_for_tickets(ids)
        # Only the tickets with an answer need their newest reply's time (#878).
        replied = await self._replies.latest_of(ids & inbound.keys())
        return StaffSupportTicketPage(
            items=[
                _item(
                    ticket,
                    names,
                    _request_of(ticket, requests),
                    replies.get(ticket.id, 0),
                    inbound.get(ticket.id),
                    replied.get(ticket.id),
                )
                for ticket in page
            ],
            next_cursor=_encode_cursor(page[-1]) if more and page else None,
        )

    async def staff_get(self, staff: UserAccount, ticket_id: uuid.UUID) -> StaffSupportTicketOut:
        """One ticket with its message, for the BDC and admins."""
        ticket = await self._tickets.get(ticket_id)
        if ticket is None:
            raise TicketNotFoundError
        logger.info(
            "support_ticket_read_by_staff",
            extra={"ticket_id": str(ticket.id), "staff_id": str(staff.id)},
        )
        return await self._detail(ticket)

    async def set_status(
        self, staff: UserAccount, ticket_id: uuid.UUID, status: TicketStatus
    ) -> StaffSupportTicketOut:
        """Moves the ticket to `status`, audited, and commits; the same status again changes
        and writes nothing. The caller's permission is asked again under the ticket's lock
        (#909)."""
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise TicketNotFoundError
        await self._permissions.current_holder(staff.id, Permission.SUPPORT_CHAT)
        previous = ticket.status
        if previous == status:
            await self._session.commit()  # nothing changed: only the locks go
            return await self._detail(ticket)
        ticket = await self._tickets.set_status(ticket_id, status)
        try:
            # In the change's transaction: an audit write that fails rolls the change back.
            await self._audit.record_staff_action(
                staff.id,
                AuditAction.SUPPORT_TICKET_SET_STATUS,
                AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket_id),
                {"status": previous.value},
                {"status": status.value},
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "support_ticket_status_changed",
            extra={
                "ticket_id": str(ticket_id),
                "staff_id": str(staff.id),
                "from_status": previous.value,
                "to_status": status.value,
            },
        )
        return await self._detail(ticket)

    async def _detail(self, ticket: SupportTicket) -> StaffSupportTicketOut:
        names = await self._users.first_names(_writers([ticket]))
        request = _request_of(ticket, await self._job_requests([ticket]))
        replies = await self._replies.of_ticket(ticket.id)
        inbound = await self._inbound.stats_for_tickets({ticket.id})
        last_reply_at = (await self._replies.latest_of({ticket.id})).get(ticket.id)
        messages = await self._inbound.newest_for_ticket(ticket.id, DETAIL_INBOUND_MAX)
        return StaffSupportTicketOut(
            **_item(
                ticket,
                names,
                request,
                await self._replies.count_of(ticket.id),
                inbound.get(ticket.id),
                last_reply_at,
            ).model_dump(),
            message=ticket.message,
            closed_at=ticket.closed_at,
            app_version=ticket.app_version,
            platform=ticket.platform,
            contact_name=ticket.contact_name,
            contact_email=ticket.contact_email,
            updated_at=ticket.updated_at,
            replies=replies,
            last_reply_at=replies[-1].created_at if replies else None,
            inbound_messages=[
                SupportInboundMessageOut(
                    id=message.id,
                    body=message.body,
                    truncated=message.truncated,
                    sender_email=message.sender_email,
                    received_at=message.received_at,
                    created_at=message.created_at,
                    attachment_count=message.attachment_count,
                )
                for message in messages
            ],
        )

    async def _job_requests(self, tickets: list[SupportTicket]) -> dict[uuid.UUID, JobRequest]:
        """The request of each ticket's job, in one statement whatever the page's size."""
        return await self._tickets.job_requests(
            {ticket.job_id for ticket in tickets if ticket.job_id is not None},
            JobPartiesReader.request_ids(),
            CustomerRequestReader.codes(),
        )

    def _size(self, limit: int | None) -> int:
        """`limit` above the maximum is capped, not refused."""
        return min(limit or self._config.list_default_limit, self._config.list_max_limit)


async def open_tickets_board(session: AsyncSession, limit: int) -> Board[OpenTicket]:
    """The tickets the team still has to settle (open or in progress), the newest first,
    each named by its topic, for the panel's home board (#777): never a message, a
    writer or a visitor's contact. The caller checks that the reader is staff. One
    statement."""
    return await SupportTicketRepository(session).open_board(limit)


async def ticket_subjects(
    session: AsyncSession, ticket_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, TicketSubject]:
    """What each ticket among `ticket_ids` is about, its topic and its job, for the admins'
    reads of the audit log (#727), in one statement; an unknown id is left out."""
    return await SupportTicketRepository(session).subjects(ticket_ids)


def _writers(tickets: list[SupportTicket]) -> set[uuid.UUID]:
    """The app users who wrote `tickets`: a visitor's ticket has none (#643)."""
    return {ticket.user_id for ticket in tickets if ticket.user_id is not None}


def _request_of(ticket: SupportTicket, requests: dict[uuid.UUID, JobRequest]) -> JobRequest | None:
    return None if ticket.job_id is None else requests.get(ticket.job_id)


def _has_unread_reply(ticket: SupportTicket, replies: ReplyStats | None) -> bool:
    """Whether the team answered after the writer's read position (#783): any answer counts
    until the first mark."""
    if replies is None:
        return False
    read_at = ticket.user_last_read_reply_at
    return read_at is None or replies.latest_at > read_at


def _my_item(ticket: SupportTicket, replies: ReplyStats | None) -> MySupportTicketOut:
    return MySupportTicketOut(
        id=ticket.id,
        topic=ticket.topic,
        job_id=ticket.job_id,
        status=ticket.status,
        created_at=ticket.created_at,
        closed_at=ticket.closed_at,
        reply_count=0 if replies is None else replies.count,
        last_reply_at=None if replies is None else replies.latest_at,
        has_unread_reply=_has_unread_reply(ticket, replies),
    )


def _needs_reply(
    ticket: SupportTicket, inbound: InboundStats | None, last_reply_at: datetime | None
) -> bool:
    """Whether the person wrote last (#878): the ticket is not closed, and an email answer of
    theirs was stored no earlier than the newest staff reply whose email was not refused (at the
    very same instant the order is not known: the ticket is marked, since a mark too many costs a
    look and a mark too few an unanswered person)."""
    if inbound is None or ticket.status is TicketStatus.CLOSED:
        return False
    return last_reply_at is None or inbound.latest_at >= last_reply_at


def _item(
    ticket: SupportTicket,
    names: PartyNames,
    request: JobRequest | None,
    reply_count: int,
    inbound: InboundStats | None,
    last_reply_at: datetime | None,
) -> StaffSupportTicketItem:
    writer = ticket.user_id
    return StaffSupportTicketItem(
        id=ticket.id,
        user_id=writer,
        # A visitor's ticket (#643): no user, so no name here; its contact is in the detail.
        user_first_name=None if writer is None else names.get(writer),
        user_deleted=writer is not None and names.is_deleted(writer),
        role=ticket.role,
        topic=ticket.topic,
        job_id=ticket.job_id,
        job_request_id=None if request is None else request.request_id,
        job_request_code=None if request is None else request.public_code,
        status=ticket.status,
        created_at=ticket.created_at,
        reply_count=reply_count,
        inbound_count=0 if inbound is None else inbound.count,
        needs_reply=_needs_reply(ticket, inbound, last_reply_at),
    )


def _encode_cursor(ticket: SupportTicket) -> str:
    raw = f"{ticket.created_at.isoformat()}|{ticket.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _replay(user: UserAccount, earlier: SupportTicket, fingerprint: str) -> CreatedTicket:
    """The ticket an earlier create with the same key wrote, when the body is the same
    (fingerprints compared in constant time); 409 when it is not. Logs never carry the key."""
    if not same_body(earlier.idempotency_fingerprint, fingerprint):
        logger.info("support_ticket_idempotency_key_reused", extra={"user_id": str(user.id)})
        raise IdempotencyKeyReusedError
    logger.info(
        "support_ticket_replayed", extra={"ticket_id": str(earlier.id), "user_id": str(user.id)}
    )
    return CreatedTicket(ticket=_created_out(earlier), created=False)


def _created_out(ticket: SupportTicket) -> SupportTicketCreatedOut:
    """What a create answers, and its replays: never the message."""
    return SupportTicketCreatedOut(id=ticket.id, status=ticket.status, created_at=ticket.created_at)


def _fingerprint(data: SupportTicketIn) -> str:
    """The body's fingerprint (app.idempotency). Text with no UTF-8 form is the validation
    error a create without a key answers too, raised before the key is looked up, so the key
    stays unused."""
    try:
        return body_fingerprint(data)
    except UnicodeEncodeError:
        raise InvalidTicketInputError from None


def _decode_cursor(cursor: str) -> Before:
    """A cursor only positions the page: whatever it holds, the caller's own list never leaves
    their tickets, and the staff list is open to staff anyway."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        created_at, ticket_id = raw.split("|")
        decoded = datetime.fromisoformat(created_at)
        if decoded.tzinfo is None:
            raise ValueError("naive timestamp")
        return decoded.astimezone(UTC), uuid.UUID(ticket_id)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise InvalidTicketInputError from None
