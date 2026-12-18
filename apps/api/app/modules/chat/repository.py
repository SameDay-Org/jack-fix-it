import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    ColumnElement,
    Join,
    Uuid,
    and_,
    case,
    func,
    literal,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, outerjoin

from app.modules.chat.models import (
    ChatOffenderFlag,
    JobChatRead,
    JobMessage,
    JobMessageDelivery,
    Receipt,
)


@dataclass(frozen=True)
class MessageRow:
    message: JobMessage
    receipt: Receipt  # with the recipient: the participant who did not send it


@dataclass(frozen=True)
class ReceiptRow:
    message_id: uuid.UUID
    receipt: Receipt  # with the recipient: the participant who did not send it


@dataclass(frozen=True)
class FlagUpsert:
    flag_id: uuid.UUID
    created: bool  # False when an open flag was there already (its count was raised)


class ChatRepository:
    """Queries only: job_messages and job_chat_reads (#71), chat_offender_flags (#72),
    job_message_deliveries (#331)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def now(self) -> datetime:
        """The database clock now (clock_timestamp), not the transaction's start time."""
        now: datetime = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
        return now

    async def add(self, message: JobMessage) -> JobMessage:
        """Inserts now (flush)."""
        self._session.add(message)
        await self._session.flush()
        return message

    async def page(
        self,
        job_id: uuid.UUID,
        parties: tuple[uuid.UUID, uuid.UUID],
        limit: int,
        before: tuple[datetime, uuid.UUID] | None,
    ) -> list[MessageRow]:
        """The job's messages newest first (created_at, then id), after the cursor `before`,
        each with its receipt (`_with_receipt`). One query."""
        source, receipt = _with_receipt(parties)
        position = tuple_(JobMessage.created_at, JobMessage.id)
        statement = (
            select(JobMessage, receipt).select_from(source).where(JobMessage.job_id == job_id)
        )
        if before is not None:
            statement = statement.where(position < tuple_(*before))
        statement = statement.order_by(JobMessage.created_at.desc(), JobMessage.id.desc())
        result = await self._session.execute(statement.limit(limit))
        return [MessageRow(message, Receipt(value)) for message, value in result]

    async def page_after(
        self,
        job_id: uuid.UUID,
        parties: tuple[uuid.UUID, uuid.UUID],
        limit: int,
        after: tuple[datetime, uuid.UUID],
    ) -> list[MessageRow]:
        """The `limit` messages of the job that come right after the position `after`
        (created_at, then id; strictly after), OLDEST first, each with its receipt
        (`_with_receipt`). One query. A job's messages commit in that order (ChatService.send),
        so nothing that commits later lands at or before a position a read returned."""
        source, receipt = _with_receipt(parties)
        position = tuple_(JobMessage.created_at, JobMessage.id)
        statement = (
            select(JobMessage, receipt)
            .select_from(source)
            .where(JobMessage.job_id == job_id, position > tuple_(*after))
            .order_by(JobMessage.created_at, JobMessage.id)
            .limit(limit)
        )
        result = await self._session.execute(statement)
        return [MessageRow(message, Receipt(value)) for message, value in result]

    async def own_receipts(
        self,
        job_id: uuid.UUID,
        parties: tuple[uuid.UUID, uuid.UUID],
        sender_id: uuid.UUID,
        limit: int,
    ) -> list[ReceiptRow]:
        """The receipts of the `limit` newest messages `sender_id` sent in the job, newest first
        (created_at, then id): ids and receipts only, never a body. One query."""
        source, receipt = _with_receipt(parties)
        statement = (
            select(JobMessage.id, receipt)
            .select_from(source)
            .where(JobMessage.job_id == job_id, JobMessage.sender_id == sender_id)
            .order_by(JobMessage.created_at.desc(), JobMessage.id.desc())
            .limit(limit)
        )
        result = await self._session.execute(statement)
        return [ReceiptRow(message_id, Receipt(value)) for message_id, value in result]

    async def get_in_job(self, job_id: uuid.UUID, message_id: uuid.UUID) -> JobMessage | None:
        """The message, only when it belongs to the job."""
        statement = select(JobMessage).where(
            JobMessage.id == message_id, JobMessage.job_id == job_id
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def move_read(self, job_id: uuid.UUID, user_id: uuid.UUID, message: JobMessage) -> None:
        """Sets the user's read marker on the job to `message`, only forward: one statement, so
        two concurrent calls cannot move it back (the later message wins). No delivery is
        written: a read message counts as delivered from this marker (`page`)."""
        statement = insert(JobChatRead).values(
            job_id=job_id,
            user_id=user_id,
            last_read_message_id=message.id,
            last_read_message_at=message.created_at,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[JobChatRead.job_id, JobChatRead.user_id],
            set_={
                "last_read_message_id": statement.excluded.last_read_message_id,
                "last_read_message_at": statement.excluded.last_read_message_at,
                "updated_at": func.now(),
            },
            where=tuple_(JobChatRead.last_read_message_at, JobChatRead.last_read_message_id)
            < tuple_(
                statement.excluded.last_read_message_at, statement.excluded.last_read_message_id
            ),
        )
        await self._session.execute(statement)

    async def mark_delivered(self, user_id: uuid.UUID, message_ids: Collection[uuid.UUID]) -> None:
        """Records each message as delivered to the user, in one statement; one recorded
        already stays as it is (a retry, or another listing at the same time: it waits for that
        one to commit, then does nothing). The rows go in id order, so two listings recording
        overlapping pages at once take their row locks in the same order and never deadlock."""
        if not message_ids:
            return
        rows = [{"message_id": m, "user_id": user_id} for m in sorted(set(message_ids))]
        statement = insert(JobMessageDelivery).values(rows)
        statement = statement.on_conflict_do_nothing(
            index_elements=[JobMessageDelivery.message_id, JobMessageDelivery.user_id]
        )
        await self._session.execute(statement)

    async def unread_counts(
        self, job_ids: Collection[uuid.UUID], user_id: uuid.UUID
    ) -> dict[uuid.UUID, int]:
        """Per job: the messages others sent after the user's read marker (all of them without
        one). Jobs with none are absent. One query."""
        if not job_ids:
            return {}
        marker = JobChatRead
        statement = (
            select(JobMessage.job_id, func.count())
            .select_from(JobMessage)
            .outerjoin(marker, and_(marker.job_id == JobMessage.job_id, marker.user_id == user_id))
            .where(
                JobMessage.job_id.in_(job_ids),
                JobMessage.sender_id != user_id,
                or_(
                    marker.id.is_(None),
                    tuple_(JobMessage.created_at, JobMessage.id)
                    > tuple_(marker.last_read_message_at, marker.last_read_message_id),
                ),
            )
            .group_by(JobMessage.job_id)
        )
        return {job_id: count for job_id, count in await self._session.execute(statement)}

    async def redacted_since(self, sender_id: uuid.UUID, window_seconds: int) -> int:
        """The sender's redacted messages, in every job, created within the last
        `window_seconds` by the database clock (strictly: one exactly that old is out)."""
        since = func.clock_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, window_seconds)
        statement = (
            select(func.count())
            .select_from(JobMessage)
            .where(
                JobMessage.sender_id == sender_id,
                JobMessage.redacted.is_(True),
                JobMessage.created_at > since,
            )
        )
        return int(await self._session.scalar(statement) or 0)

    async def raise_flag(self, user_id: uuid.UUID, job_id: uuid.UUID, count: int) -> FlagUpsert:
        """Raises the user's open flag to `count` (never lowers it), or opens one. Safe under
        concurrency: an insert that meets another's open flag (the partial unique index) does
        nothing, having waited for it to commit, and the update after it raises that flag."""
        open_flag = ChatOffenderFlag.user_id == user_id, ChatOffenderFlag.resolved_at.is_(None)
        raise_count = (
            update(ChatOffenderFlag)
            .where(*open_flag)
            .values(
                window_count=func.greatest(ChatOffenderFlag.window_count, count),
                updated_at=func.now(),
            )
            .returning(ChatOffenderFlag.id)
        )
        if (flag_id := await self._session.scalar(raise_count)) is not None:
            return FlagUpsert(flag_id=flag_id, created=False)
        opened = (
            insert(ChatOffenderFlag)
            .values(user_id=user_id, job_id=job_id, window_count=count)
            .on_conflict_do_nothing(
                index_elements=[ChatOffenderFlag.user_id],
                index_where=ChatOffenderFlag.resolved_at.is_(None),
            )
            .returning(ChatOffenderFlag.id)
        )
        if (flag_id := await self._session.scalar(opened)) is not None:
            return FlagUpsert(flag_id=flag_id, created=True)
        flag_id = await self._session.scalar(raise_count)
        if flag_id is None:  # opened by another transaction and resolved in between
            raise RuntimeError("chat offender flag vanished")
        return FlagUpsert(flag_id=flag_id, created=False)

    async def flags(
        self, *, open_only: bool, limit: int, before: tuple[datetime, uuid.UUID] | None
    ) -> list[ChatOffenderFlag]:
        """Open (or resolved) flags newest first by (created_at, id), after the cursor."""
        resolved = ChatOffenderFlag.resolved_at
        statement = select(ChatOffenderFlag).where(
            resolved.is_(None) if open_only else resolved.is_not(None)
        )
        if before is not None:
            statement = statement.where(
                tuple_(ChatOffenderFlag.created_at, ChatOffenderFlag.id) < tuple_(*before)
            )
        statement = statement.order_by(
            ChatOffenderFlag.created_at.desc(), ChatOffenderFlag.id.desc()
        )
        return list((await self._session.scalars(statement.limit(limit))).all())

    async def clear_expired_originals(self, now: datetime, limit: int) -> int:
        """Clears the originals of at most `limit` messages whose original_expires_at is at or
        before `now`, skipping rows another transaction holds; how many it cleared.

        The due ids are a MATERIALIZED CTE, run once. As `id IN (subquery)` the planner may
        rescan the subquery once per row (a nested-loop semi join, e.g. on a freshly analyzed
        small table), and each rescan skips the rows this UPDATE already changed and locks the
        next ones, so one batch cleared every due row (#386)."""
        due = (
            select(JobMessage.id)
            .where(JobMessage.original_expires_at <= now)
            .order_by(JobMessage.original_expires_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .cte("due")
            .prefix_with("MATERIALIZED")
        )
        statement = (
            update(JobMessage)
            .where(JobMessage.id.in_(select(due.c.id)))
            .values(
                original_ciphertext=None,
                original_key_id=None,
                original_expires_at=None,
                updated_at=func.now(),
            )
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        return int(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE


def _with_receipt(parties: tuple[uuid.UUID, uuid.UUID]) -> tuple[Join, ColumnElement[str]]:
    """job_messages joined to what a message's receipt reads, and that receipt: how far each
    message got with its recipient, the one of the two `parties` (customer, pro user) who did
    not send it. Outer joins on the recipient's read marker row ((job_id, user_id) is unique)
    and on the message's delivery to them ((message_id, user_id) is unique): at most one row
    each, so a statement over it keeps one row per message."""
    customer_id, pro_user_id = parties
    read = aliased(JobChatRead)
    delivery = aliased(JobMessageDelivery)
    recipient_id = case(
        (JobMessage.sender_id == customer_id, literal(pro_user_id, Uuid)),
        else_=literal(customer_id, Uuid),
    )
    position = tuple_(JobMessage.created_at, JobMessage.id)
    # Read first: reading implies delivered, with or without a delivery row. A missing
    # marker row compares as NULL: the case moves on.
    receipt = case(
        (
            tuple_(read.last_read_message_at, read.last_read_message_id) >= position,
            literal(Receipt.SEEN.value),
        ),
        (delivery.id.is_not(None), literal(Receipt.DELIVERED.value)),
        else_=literal(Receipt.SENT.value),
    )
    source = outerjoin(
        JobMessage, read, and_(read.job_id == JobMessage.job_id, read.user_id == recipient_id)
    ).outerjoin(
        delivery, and_(delivery.message_id == JobMessage.id, delivery.user_id == recipient_id)
    )
    return source, receipt
