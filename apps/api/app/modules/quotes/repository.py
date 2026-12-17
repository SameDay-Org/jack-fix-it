import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import Subquery, and_, case, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.quotes.models import Quote, QuoteStatus


class QuoteRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def starts() -> Subquery:
        """Every quote's id (`quote_id`) and proposed start (`start_at`), as a subquery for
        another module's query."""
        return select(
            Quote.id.label("quote_id"), Quote.proposed_start_at.label("start_at")
        ).subquery()

    @staticmethod
    def pending_by_request() -> Subquery:
        """Per request with a pending quote: its id (`request_id`), how many are pending
        (`pending`) and when the oldest was sent (`oldest_at`), as a subquery for another
        module's query. A request with none has no row."""
        return (
            select(
                Quote.request_id.label("request_id"),
                func.count().label("pending"),
                func.min(Quote.created_at).label("oldest_at"),
            )
            .where(Quote.status == QuoteStatus.PENDING)
            .group_by(Quote.request_id)
            .subquery()
        )

    async def of_request(self, request_id: uuid.UUID) -> list[Quote]:
        """Every quote of the request, whatever its status, newest first."""
        statement = (
            select(Quote)
            .where(Quote.request_id == request_id)
            .order_by(Quote.created_at.desc(), Quote.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def proposed_starts(
        self, quote_ids: Collection[uuid.UUID]
    ) -> list[tuple[uuid.UUID, datetime]]:
        """(id, proposed_start_at) only."""
        if not quote_ids:
            return []
        statement = select(Quote.id, Quote.proposed_start_at).where(Quote.id.in_(quote_ids))
        return [(row[0], row[1]) for row in (await self._session.execute(statement)).all()]

    async def exists_for(self, request_id: uuid.UUID, pro_id: uuid.UUID) -> bool:
        statement = select(exists().where(Quote.request_id == request_id, Quote.pro_id == pro_id))
        return bool(await self._session.scalar(statement))

    async def open_of_request(self, request_id: uuid.UUID, now: datetime) -> list[Quote]:
        """The request's accepted quote and its pending ones still before expires_at (whether
        or not the expiry worker has marked them yet), cheapest first, then oldest, then by id."""
        statement = (
            select(Quote)
            .where(
                Quote.request_id == request_id,
                or_(
                    Quote.status == QuoteStatus.ACCEPTED,
                    and_(Quote.status == QuoteStatus.PENDING, Quote.expires_at > now),
                ),
            )
            .order_by(Quote.amount_cents, Quote.created_at, Quote.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def get_of_request_for_update(
        self, quote_id: uuid.UUID, request_id: uuid.UUID
    ) -> Quote | None:
        """The quote, locked until the transaction ends; None when it is not a quote of this
        request. Take the request's lock first. populate_existing: a waiter gets the row as the
        transaction that held the lock left it."""
        statement = (
            select(Quote)
            .where(Quote.id == quote_id, Quote.request_id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def mark_accepted(self, quote_id: uuid.UUID) -> bool:
        """pending -> accepted; a conditional UPDATE, so it happens once, and it leaves nothing
        pending for the request's transition that follows (the session's copy of the quote is
        synchronized, not made dirty). False when the quote was no longer pending."""
        statement = (
            update(Quote)
            .where(Quote.id == quote_id, Quote.status == QuoteStatus.PENDING)
            .values(status=QuoteStatus.ACCEPTED)
            .returning(Quote.id)
        )
        return (await self._session.scalar(statement)) is not None

    async def add(self, quote: Quote) -> Quote:
        """Inserts now (flush): a second quote by the pro on the request fails here, on the
        UNIQUE (request_id, pro_id), and the database sets id, status and timestamps."""
        self._session.add(quote)
        await self._session.flush()
        await self._session.refresh(quote)
        return quote

    async def requests_with_due_quotes(
        self, now: datetime, after: uuid.UUID | None, limit: int
    ) -> list[uuid.UUID]:
        """The requests with a pending quote whose expires_at is `now` or earlier, by id, after
        `after` (a keyset: each one comes up once per sweep). Nothing is locked."""
        due = [Quote.status == QuoteStatus.PENDING, Quote.expires_at <= now]
        if after is not None:
            due.append(Quote.request_id > after)
        statement = (
            select(Quote.request_id)
            .where(*due)
            .group_by(Quote.request_id)
            .order_by(Quote.request_id)
            .limit(limit)
        )
        return list((await self._session.scalars(statement)).all())

    async def expire_due(self, request_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
        """pending -> expired for the request's quotes whose expires_at is `now` or earlier; a
        conditional UPDATE, so a quote accepted or expired meanwhile is left as it is. Take the
        request's lock first. The ids of the quotes it expired, in id order."""
        statement = (
            update(Quote)
            .where(
                Quote.request_id == request_id,
                Quote.status == QuoteStatus.PENDING,
                Quote.expires_at <= now,
            )
            .values(status=QuoteStatus.EXPIRED)
            .returning(Quote.id)
        )
        return sorted((await self._session.scalars(statement)).all())

    async def expire_pending(self, request_id: uuid.UUID) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """pending -> expired for every quote of the request, due or not; a conditional
        UPDATE. Take the request's lock first. The (id, pro_id) of each, in id order."""
        statement = (
            update(Quote)
            .where(Quote.request_id == request_id, Quote.status == QuoteStatus.PENDING)
            .values(status=QuoteStatus.EXPIRED)
            .returning(Quote.id, Quote.pro_id)
        )
        rows = (await self._session.execute(statement)).all()
        return sorted((row.id, row.pro_id) for row in rows)

    async def has_live(self, request_id: uuid.UUID) -> bool:
        """Whether the request still has a pending or an accepted quote."""
        statement = select(
            exists().where(
                Quote.request_id == request_id,
                Quote.status.in_([QuoteStatus.PENDING, QuoteStatus.ACCEPTED]),
            )
        )
        return bool(await self._session.scalar(statement))

    async def reject_pending_except(
        self, request_id: uuid.UUID, kept_quote_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """pending -> rejected for the request's quotes other than `kept_quote_id`; a
        conditional UPDATE. Take the request's lock first. The ids it rejected, in id order."""
        statement = (
            update(Quote)
            .where(
                Quote.request_id == request_id,
                Quote.id != kept_quote_id,
                Quote.status == QuoteStatus.PENDING,
            )
            .values(status=QuoteStatus.REJECTED)
            .returning(Quote.id)
        )
        return sorted((await self._session.scalars(statement)).all())

    async def unaccept(self, quote_id: uuid.UUID, now: datetime) -> QuoteStatus | None:
        """accepted -> pending when expires_at is after `now`, else expired; a conditional
        UPDATE, so it happens once. Take the request's lock first. The new status, or None when
        the quote was not accepted."""
        statement = (
            update(Quote)
            .where(Quote.id == quote_id, Quote.status == QuoteStatus.ACCEPTED)
            .values(
                status=case(
                    (Quote.expires_at > now, QuoteStatus.PENDING.value),
                    else_=QuoteStatus.EXPIRED.value,
                )
            )
            .returning(Quote.status)
        )
        status = await self._session.scalar(statement)
        return None if status is None else QuoteStatus(status)
