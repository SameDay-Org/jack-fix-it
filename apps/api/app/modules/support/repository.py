import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import Select, Subquery, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.board import Board, board_statement, read_board
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntity, AuditEntityType
from app.modules.support.models import (
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketInboundMessage,
    SupportTicketReply,
    TicketStatus,
    TicketTopic,
)

# The audit rows that each stand for one email a reply sent: a first send, and every new attempt
# of a resend (a failed one, or a confirmed unknown one). The daily cap counts them (#818).
EMAIL_ATTEMPT_ACTIONS: Final = (
    AuditAction.SUPPORT_TICKET_REPLY,
    AuditAction.SUPPORT_TICKET_REPLY_RESEND,
)

# The audit rows that each stand for one email answer stored on a ticket (#878): its caps count
# them, so an erased answer gives no slot back.
INBOUND_MESSAGE_ACTIONS: Final = (AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE,)

# Where a page starts: strictly before this (created_at, id).
Before = tuple[datetime, uuid.UUID]


@dataclass(frozen=True)
class Claim:
    """One claim of a reply's email: the attempt it sends (the provider's key) and the token that
    names THIS claim, since a retry of the same attempt is a new claim with the same attempt.
    The outcome of a try is recorded only for its own claim."""

    attempt: int
    seq: int


@dataclass(frozen=True)
class JobRequest:
    """The request a ticket's job belongs to: its id and public code (#503)."""

    request_id: uuid.UUID
    public_code: str


@dataclass(frozen=True)
class ReplyStats:
    """A ticket's staff replies, counted, and when the newest was written."""

    count: int
    latest_at: datetime


@dataclass(frozen=True)
class KeyedTicket:
    """A ticket found by its Idempotency-Key, and whether it was made within the window."""

    ticket: SupportTicket
    fresh: bool


@dataclass(frozen=True)
class OpenTicket:
    """A ticket the team still has to settle, as the home board names it (#777): by its
    topic. Never its message, its writer or a visitor's contact."""

    id: uuid.UUID
    created_at: datetime
    topic: TicketTopic


@dataclass(frozen=True)
class TicketSubject:
    """What a ticket is about, as the audit log's readers name it (#727): its topic and its
    job. Never its message, its writer or a visitor's contact."""

    topic: TicketTopic
    job_id: uuid.UUID | None


class SupportTicketRepository:
    """Queries only: support_tickets."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def open_board(self, limit: int) -> Board[OpenTicket]:
        """The tickets open or in progress (`page`'s rows for those two statuses), the
        newest first, for the home board (#777). The statuses are named, so the staff
        list's index (status, created_at, id) serves it. One statement."""
        statement = board_statement(
            select(SupportTicket.id, SupportTicket.created_at, SupportTicket.topic).where(
                SupportTicket.status.in_((TicketStatus.OPEN, TicketStatus.IN_PROGRESS))
            ),
            SupportTicket.id,
            SupportTicket.created_at,
            oldest_first=False,
            limit=limit,
        )
        return await read_board(
            self._session, statement, lambda row: OpenTicket(row[0], row[1], row[2])
        )

    async def subjects(self, ticket_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, TicketSubject]:
        """What each ticket among `ticket_ids` is about, in one statement."""
        if not ticket_ids:
            return {}
        statement = select(SupportTicket.id, SupportTicket.topic, SupportTicket.job_id).where(
            SupportTicket.id.in_(ticket_ids)
        )
        return {
            ticket_id: TicketSubject(topic, job_id)
            for ticket_id, topic, job_id in await self._session.execute(statement)
        }

    @staticmethod
    def open_job_ids() -> Select[uuid.UUID | None]:
        """The jobs a ticket that is not closed is about, as a statement for another module's
        query."""
        return select(SupportTicket.job_id).where(
            SupportTicket.job_id.is_not(None), SupportTicket.status != TicketStatus.CLOSED
        )

    async def job_requests(
        self, job_ids: Collection[uuid.UUID], jobs: Subquery, codes: Subquery
    ) -> dict[uuid.UUID, JobRequest]:
        """Each job's request among `job_ids`, in one statement: `jobs` maps a job to its
        request (`job_id`, `request_id`: the jobs module's), `codes` a request to its public
        code (`request_id`, `public_code`: the requests module's)."""
        if not job_ids:
            return {}
        statement = (
            select(jobs.c.job_id, jobs.c.request_id, codes.c.public_code)
            .join(codes, codes.c.request_id == jobs.c.request_id)
            .where(jobs.c.job_id.in_(job_ids))
        )
        return {
            row.job_id: JobRequest(row.request_id, row.public_code)
            for row in await self._session.execute(statement)
        }

    async def add(self, ticket: SupportTicket) -> SupportTicket:
        """Inserts the ticket and reads back what Postgres set (id, status, timestamps)."""
        self._session.add(ticket)
        await self._session.flush()
        await self._session.refresh(ticket)
        return ticket

    async def by_idempotency_key(
        self, user_id: uuid.UUID, key: uuid.UUID, *, window_seconds: int
    ) -> KeyedTicket | None:
        """The user's ticket made with `key`, of any age (the unique index allows one), and
        whether it was made within the last `window_seconds` by the clock that set its
        created_at: the database's now(), which is one instant for a whole transaction, so the
        rate limit's look and the create's agree. populate_existing: read again after a racing
        create committed it."""
        fresh = SupportTicket.created_at > func.now() - timedelta(seconds=window_seconds)
        statement = (
            select(SupportTicket, fresh.label("fresh"))
            .where(SupportTicket.user_id == user_id, SupportTicket.idempotency_key == key)
            .execution_options(populate_existing=True)
        )
        found = (await self._session.execute(statement)).one_or_none()
        return None if found is None else KeyedTicket(ticket=found[0], fresh=found[1])

    async def release_idempotency_key(self, ticket: SupportTicket) -> None:
        """Clears a key older than the window from the ticket it made (loaded by
        by_idempotency_key), so a new ticket may take it. A racing create that released it
        first leaves it cleared all the same."""
        ticket.idempotency_key = None
        ticket.idempotency_fingerprint = None
        await self._session.flush()

    async def set_status(self, ticket_id: uuid.UUID, status: TicketStatus) -> SupportTicket:
        """Moves the ticket to `status` in one statement, so status and closed_at reach the
        database together (closed_at_matches_status): closed_at is the database clock while
        the ticket is closed, and cleared otherwise. Returns the ticket as written. The caller
        holds the row's lock (get_for_update)."""
        statement = (
            update(SupportTicket)
            .where(SupportTicket.id == ticket_id)
            .values(status=status, closed_at=func.now() if status == TicketStatus.CLOSED else None)
            .returning(SupportTicket)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one()

    async def get(self, ticket_id: uuid.UUID) -> SupportTicket | None:
        return await self._session.get(SupportTicket, ticket_id)

    async def get_of_user(self, ticket_id: uuid.UUID, user_id: uuid.UUID) -> SupportTicket | None:
        """The ticket as last committed, only when the user wrote it: the user is part of the
        statement, so nothing of anybody else's ticket is ever loaded (#783)."""
        statement = (
            select(SupportTicket)
            .where(SupportTicket.id == ticket_id, SupportTicket.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def move_read(self, ticket_id: uuid.UUID, user_id: uuid.UUID, up_to: datetime) -> None:
        """Moves the writer's read position on their ticket to `up_to`, only forward: one
        statement, so two at once cannot move it back (#783). `updated_at` stays: staff read it
        as the ticket's last change, and reading changes nothing of the ticket."""
        statement = (
            update(SupportTicket)
            .where(
                SupportTicket.id == ticket_id,
                SupportTicket.user_id == user_id,
                or_(
                    SupportTicket.user_last_read_reply_at.is_(None),
                    SupportTicket.user_last_read_reply_at < up_to,
                ),
            )
            .values(user_last_read_reply_at=up_to, updated_at=SupportTicket.updated_at)
            .execution_options(synchronize_session=False)
        )
        await self._session.execute(statement)

    async def by_reply_token(self, token: str) -> SupportTicket | None:
        """The ticket a reply token names (#878), as last committed; None for a token no
        ticket has (never issued, or cleared when its writer's account was deleted)."""
        statement = (
            select(SupportTicket)
            .where(SupportTicket.reply_token == token)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def set_reply_token(self, ticket_id: uuid.UUID, token: str) -> str:
        """Gives the ticket its reply token unless it has one (#878); the token it has now.
        The caller holds the row's lock (get_for_update)."""
        statement = (
            update(SupportTicket)
            .where(SupportTicket.id == ticket_id)
            .values(reply_token=func.coalesce(SupportTicket.reply_token, token))
            .returning(SupportTicket.reply_token)
            .execution_options(synchronize_session=False)
        )
        return str((await self._session.scalars(statement)).one())

    async def get_for_update(self, ticket_id: uuid.UUID) -> SupportTicket | None:
        """The ticket as last committed, its row locked until the caller's transaction ends:
        two staff changing one ticket run one after the other."""
        statement = (
            select(SupportTicket)
            .where(SupportTicket.id == ticket_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def page_of_user(
        self, user_id: uuid.UUID, *, limit: int, before: Before | None
    ) -> list[SupportTicket]:
        """One user's tickets, newest first by (created_at, id), after the cursor. The user is
        always part of the statement: a cursor only positions the page inside their own."""
        statement = select(SupportTicket).where(SupportTicket.user_id == user_id)
        return await self._page(statement, limit, before)

    async def page(
        self, *, status: TicketStatus | None, limit: int, before: Before | None
    ) -> list[SupportTicket]:
        """Everyone's tickets for staff, newest first: one status, or all of them (None)."""
        statement = select(SupportTicket)
        if status is not None:
            statement = statement.where(SupportTicket.status == status)
        return await self._page(statement, limit, before)

    async def _page(
        self, statement: Select[SupportTicket], limit: int, before: Before | None
    ) -> list[SupportTicket]:
        if before is not None:
            statement = statement.where(
                tuple_(SupportTicket.created_at, SupportTicket.id) < tuple_(*before)
            )
        statement = statement.order_by(SupportTicket.created_at.desc(), SupportTicket.id.desc())
        return list((await self._session.scalars(statement.limit(limit))).all())


@dataclass(frozen=True)
class InboundStats:
    """A ticket's stored email answers: how many, and when the newest was stored."""

    count: int
    latest_at: datetime


@dataclass(frozen=True)
class NewInboundMessage:
    """One email answer to store: PII, never logged."""

    ticket_id: uuid.UUID
    provider_email_id: str
    sender_email: str
    body: str | None  # None: no text of the person's was found, in a mail of files or in a cut one
    truncated: bool
    attachment_count: int
    received_at: datetime | None  # None: the provider gave no usable time, the database's is used


class SupportInboundRepository:
    """Queries only: support_ticket_inbound_messages (#878)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def exists(self, provider_email_id: str) -> bool:
        """Whether the received email is stored already, as last committed."""
        statement = select(SupportTicketInboundMessage.id).where(
            SupportTicketInboundMessage.provider_email_id == provider_email_id
        )
        return (await self._session.scalar(statement)) is not None

    async def add(self, message: NewInboundMessage) -> uuid.UUID | None:
        """Inserts the answer unless its received email is stored already (the unique index
        decides, whatever ticket the earlier one is on); its id, None when it was."""
        statement = (
            insert(SupportTicketInboundMessage)
            .values(
                ticket_id=message.ticket_id,
                provider_email_id=message.provider_email_id,
                sender_email=message.sender_email,
                body=message.body,
                truncated=message.truncated,
                attachment_count=message.attachment_count,
                # The clock now, under the ticket's lock the caller holds, as a reply's: the
                # later of the two in the thread has the later time (who wrote last).
                created_at=func.clock_timestamp(),
                # Never ahead of the database's clock, whatever the provider's says.
                received_at=func.least(func.coalesce(message.received_at, func.now()), func.now()),
            )
            .on_conflict_do_nothing(index_elements=[SupportTicketInboundMessage.provider_email_id])
            .returning(SupportTicketInboundMessage.id)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def count_for_ticket_since(self, ticket_id: uuid.UUID, window: timedelta) -> int:
        """The answers stored on the ticket within the last `window`, by the database's clock:
        one per audit row, written with each (the log is append-only, so an erased answer still
        counts)."""
        statement = AuditService.count_for_entity_since(
            AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket_id),
            func.now() - window,
            INBOUND_MESSAGE_ACTIONS,
        )
        return int(await self._session.scalar(statement) or 0)

    async def count_all_since(self, window: timedelta) -> int:
        """The answers stored on ANY ticket within the last `window`, counted the same way."""
        statement = AuditService.count_all_since(func.now() - window, INBOUND_MESSAGE_ACTIONS)
        return int(await self._session.scalar(statement) or 0)

    async def lock_cap(self) -> None:
        """Serializes the hourly cap's check and insert across ALL tickets: a transaction-scoped
        advisory lock, released at commit or rollback. Taken LAST by the one writer of answers
        (after its ticket's row), which takes no other lock; nothing else takes this one."""
        await self._session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended("support_inbound_cap", 0)))
        )

    async def newest_for_ticket(
        self, ticket_id: uuid.UUID, limit: int
    ) -> list[SupportTicketInboundMessage]:
        """The ticket's latest `limit` answers, oldest first."""
        statement = (
            select(SupportTicketInboundMessage)
            .where(SupportTicketInboundMessage.ticket_id == ticket_id)
            .order_by(
                SupportTicketInboundMessage.created_at.desc(), SupportTicketInboundMessage.id.desc()
            )
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return list(reversed((await self._session.scalars(statement)).all()))

    async def stats_for_tickets(
        self, ticket_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, InboundStats]:
        """Each ticket's answers, counted, with the time the newest was stored, in one
        statement; a ticket with none is not in it."""
        if not ticket_ids:
            return {}
        statement = (
            select(
                SupportTicketInboundMessage.ticket_id,
                func.count(),
                func.max(SupportTicketInboundMessage.created_at),
            )
            .where(SupportTicketInboundMessage.ticket_id.in_(ticket_ids))
            .group_by(SupportTicketInboundMessage.ticket_id)
        )
        return {
            row[0]: InboundStats(count=int(row[1]), latest_at=row[2])
            for row in await self._session.execute(statement)
        }

    async def delete_of_writer(self, user_id: uuid.UUID) -> int:
        """Deletes the answers on every ticket of the user (account deletion, #97); how many."""
        tickets = select(SupportTicket.id).where(SupportTicket.user_id == user_id)
        result = await self._session.execute(
            delete(SupportTicketInboundMessage)
            .where(SupportTicketInboundMessage.ticket_id.in_(tickets))
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of a write


class SupportReplyRepository:
    """Queries only: support_ticket_replies (#775)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, reply: SupportTicketReply) -> SupportTicketReply:
        """Inserts the reply and reads back what Postgres set (id, timestamps)."""
        self._session.add(reply)
        await self._session.flush()
        await self._session.refresh(reply)
        return reply

    async def get(self, reply_id: uuid.UUID) -> SupportTicketReply | None:
        """The reply as last committed or flushed (read again, never from the identity map)."""
        statement = (
            select(SupportTicketReply)
            .where(SupportTicketReply.id == reply_id)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def by_idempotency_key(
        self, staff_id: uuid.UUID, key: uuid.UUID
    ) -> SupportTicketReply | None:
        """The staff member's reply made with `key`. populate_existing: read again after a
        racing send committed it."""
        statement = (
            select(SupportTicketReply)
            .where(
                SupportTicketReply.staff_user_id == staff_id,
                SupportTicketReply.idempotency_key == key,
            )
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def get_for_update(self, reply_id: uuid.UUID) -> SupportTicketReply | None:
        """The reply as last committed, its row locked until the caller's transaction ends:
        two staff sending one reply again run one after the other."""
        statement = (
            select(SupportTicketReply)
            .where(SupportTicketReply.id == reply_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def count_for_ticket(self, ticket_id: uuid.UUID) -> int:
        statement = select(func.count()).where(SupportTicketReply.ticket_id == ticket_id)
        return int(await self._session.scalar(statement) or 0)

    async def count_attempts_by_staff_since(self, staff_id: uuid.UUID, window: timedelta) -> int:
        """The emails the staff member's replies sent within the last `window`, by the
        database's clock (#829): one per audit row of their first sends and one per audit row of
        their resends, each written in the transaction that claimed the attempt. Counted from the
        audit log, like the all-staff count: a resend is an email too, and a deleted reply row
        would give its slot back."""
        statement = AuditService.count_by_actor_since(
            staff_id, func.now() - window, EMAIL_ATTEMPT_ACTIONS
        )
        return int(await self._session.scalar(statement) or 0)

    async def counts_for_tickets(self, ticket_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Each ticket's reply count, in one statement; a ticket with none is not in it."""
        if not ticket_ids:
            return {}
        statement = (
            select(SupportTicketReply.ticket_id, func.count())
            .where(SupportTicketReply.ticket_id.in_(ticket_ids))
            .group_by(SupportTicketReply.ticket_id)
        )
        return {row[0]: int(row[1]) for row in await self._session.execute(statement)}

    async def latest_for_tickets(
        self, ticket_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, datetime]:
        """When each ticket's newest reply was written, in one statement; a ticket with none is
        not in it (#878: whether the person wrote last). A reply whose email the provider refused
        does not count: its email is still owed, even when its writer reads it in the app."""
        if not ticket_ids:
            return {}
        statement = (
            select(SupportTicketReply.ticket_id, func.max(SupportTicketReply.created_at))
            .where(
                SupportTicketReply.ticket_id.in_(ticket_ids),
                SupportTicketReply.email_status != ReplyEmailStatus.FAILED,
            )
            .group_by(SupportTicketReply.ticket_id)
        )
        return {row[0]: row[1] for row in await self._session.execute(statement)}

    async def stats_for_tickets(
        self, ticket_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, ReplyStats]:
        """Each ticket's replies, counted, with the time of the newest, in one statement; a
        ticket with none is not in it. Every reply counts, one whose email was refused too: its
        writer reads it in the app (#783). `latest_for_tickets` is the team's question."""
        if not ticket_ids:
            return {}
        statement = (
            select(
                SupportTicketReply.ticket_id,
                func.count(),
                func.max(SupportTicketReply.created_at),
            )
            .where(SupportTicketReply.ticket_id.in_(ticket_ids))
            .group_by(SupportTicketReply.ticket_id)
        )
        return {
            row[0]: ReplyStats(count=int(row[1]), latest_at=row[2])
            for row in await self._session.execute(statement)
        }

    async def written_at(self, ticket_id: uuid.UUID, reply_id: uuid.UUID) -> datetime | None:
        """When the reply was written, only when it is on the ticket (#783)."""
        statement = select(SupportTicketReply.created_at).where(
            SupportTicketReply.id == reply_id, SupportTicketReply.ticket_id == ticket_id
        )
        written: datetime | None = await self._session.scalar(statement)
        return written

    async def newest_for_ticket(self, ticket_id: uuid.UUID, limit: int) -> list[SupportTicketReply]:
        """The ticket's latest `limit` replies, oldest first."""
        statement = (
            select(SupportTicketReply)
            .where(SupportTicketReply.ticket_id == ticket_id)
            .order_by(SupportTicketReply.created_at.desc(), SupportTicketReply.id.desc())
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return list(reversed((await self._session.scalars(statement)).all()))

    async def lock_staff_budget(self, staff_id: uuid.UUID) -> None:
        """Serializes the staff member's reply limit check and insert across tickets (#775): a
        transaction-scoped advisory lock keyed by the staff id, released at commit or rollback.
        Taken after the row locks (the ticket's or the reply's, then the staff member's own, #909),
        always in that order, by the one writer of replies."""
        await self._session.execute(
            select(
                func.pg_advisory_xact_lock(func.hashtextextended(f"support_reply:{staff_id}", 0))
            )
        )

    async def lock_daily_cap(self) -> None:
        """Serializes the global daily cap's check and insert across ALL staff (#818): a
        transaction-scoped advisory lock, released at commit or rollback. Taken last of the reply
        writer's locks (the ticket's or the reply's row, the staff member's own, their budget, then
        this one), always in that order."""
        await self._session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended("support_reply_daily_cap", 0)))
        )

    async def count_email_attempts_since(self, window: timedelta) -> int:
        """The emails the replies sent within the last `window` by ANY staff member, by the
        database's clock (#818): one per audit row of a first send and one per audit row of a
        resend, each written in the transaction that claimed the attempt. Counted from the audit
        log on purpose: it is append-only and an account deletion never touches it, while a
        deleted reply row would give its slot back."""
        statement = AuditService.count_all_since(func.now() - window, EMAIL_ATTEMPT_ACTIONS)
        return int(await self._session.scalar(statement) or 0)

    async def stale_sending(
        self, reply_ids: Collection[uuid.UUID], waited: timedelta
    ) -> set[uuid.UUID]:
        """The replies that have been `sending` for more than `waited`, by the database's clock
        AT THIS CALL (clock_timestamp, not the transaction's start: a long transaction must never
        make a reply look younger than it is... nor older: both claim and read use the statement's
        own time). Past the sending timeout a reply has no dispatch in flight (the start limit
        and the send's cap are shorter: checked at startup), so it counts as `unconfirmed`. A
        coarse clock: it only ends the wait, it never authorizes a dispatch."""
        if not reply_ids:
            return set()
        statement = select(SupportTicketReply.id).where(
            SupportTicketReply.id.in_(reply_ids),
            SupportTicketReply.email_status == ReplyEmailStatus.SENDING,
            SupportTicketReply.claimed_at < func.clock_timestamp() - waited,
        )
        return set((await self._session.scalars(statement)).all())

    async def mark_unconfirmed(self, reply_id: uuid.UUID, seen: Claim) -> bool:
        """sending -> unconfirmed (terminal), only while `seen`, the claim the caller read under
        the row's lock, is still the current one. Whether it was."""
        result = await self._session.execute(
            update(SupportTicketReply)
            .where(
                SupportTicketReply.id == reply_id,
                SupportTicketReply.email_status == ReplyEmailStatus.SENDING,
                SupportTicketReply.send_attempts == seen.attempt,
                SupportTicketReply.claim_seq == seen.seq,
            )
            .values(email_status=ReplyEmailStatus.UNCONFIRMED)
            .execution_options(synchronize_session=False)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE

    async def claim_attempt(self, reply_id: uuid.UUID, seen: Claim) -> Claim | None:
        """Claims a NEW try of the reply's email: status `sending`, the next attempt number (the
        provider's key: every try is a new message, dispatched once) and a new claim token, with
        the claim's time taken at this statement. Only while `seen`, the claim the caller read
        under the row's lock, is still the current one; None when it is not. The caller commits
        BEFORE the email goes."""
        statement = (
            update(SupportTicketReply)
            .where(
                SupportTicketReply.id == reply_id,
                SupportTicketReply.send_attempts == seen.attempt,
                SupportTicketReply.claim_seq == seen.seq,
            )
            .values(
                email_status=ReplyEmailStatus.SENDING,
                send_attempts=SupportTicketReply.send_attempts + 1,
                claim_seq=SupportTicketReply.claim_seq + 1,
                claimed_at=func.clock_timestamp(),
                updated_at=func.now(),
            )
            .returning(SupportTicketReply.send_attempts, SupportTicketReply.claim_seq)
            .execution_options(synchronize_session=False)
        )
        row = (await self._session.execute(statement)).one_or_none()
        return None if row is None else Claim(attempt=int(row[0]), seq=int(row[1]))

    async def finish_attempt(
        self, reply_id: uuid.UUID, claim: Claim, outcome: ReplyEmailStatus
    ) -> bool:
        """Records how the try of `claim` ended: `sent` or `failed`. A compare-and-set on the exact
        claim (attempt AND token): once a newer claim exists (a retry of the same attempt, a new
        attempt) a late answer of this one is dropped and changes nothing; False then. `failed`
        only while it is still `sending`; `sent` also over the `unconfirmed` that this very claim
        was moved to while its answer was on the way (a delivery is a fact)."""
        allowed = (
            [ReplyEmailStatus.SENDING]
            if outcome is ReplyEmailStatus.FAILED
            else [ReplyEmailStatus.SENDING, ReplyEmailStatus.UNCONFIRMED]
        )
        result = await self._session.execute(
            update(SupportTicketReply)
            .where(
                SupportTicketReply.id == reply_id,
                SupportTicketReply.email_status.in_(allowed),
                SupportTicketReply.send_attempts == claim.attempt,
                SupportTicketReply.claim_seq == claim.seq,
            )
            .values(email_status=outcome)
            .execution_options(synchronize_session=False)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE

    async def delete_of_writer(self, user_id: uuid.UUID) -> int:
        """Deletes the replies on every ticket of the user (account deletion, #97); how many."""
        tickets = select(SupportTicket.id).where(SupportTicket.user_id == user_id)
        result = await self._session.execute(
            delete(SupportTicketReply)
            .where(SupportTicketReply.ticket_id.in_(tickets))
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of a write
