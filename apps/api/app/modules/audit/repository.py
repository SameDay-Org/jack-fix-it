import uuid
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Final

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Select,
    and_,
    any_,
    func,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.audit.models import AuditLog
from app.modules.audit.types import (
    AuditAction,
    AuditEntityType,
    AuditEntry,
    AuditMatch,
    AuditRows,
    AuditState,
)

# Where a page starts: strictly before this row, by its (created_at, id).
Before = tuple[datetime, uuid.UUID]

# The place of a row with no number: before them all. Spelled out, not a bound value, so that every
# plan has the indexes' own expression in it (models.WRITTEN_PLACE).
_UNNUMBERED: Final = literal_column("0", BigInteger)


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def count_since(
        actor_user_id: uuid.UUID,
        since: datetime | ColumnElement[datetime],
        matches: Sequence[AuditMatch],
    ) -> Select[int]:
        """How many rows `actor_user_id` wrote from `since` on that one of `matches`
        takes, as a statement for another module's query: a number, never a row.
        The two indexes of #795 let Postgres read only the rows from `since` on, the actor's
        or everyone's, and not all the actor ever wrote."""
        taken = [
            AuditLog.action == match.action.value
            if match.after_key is None
            else and_(
                AuditLog.action == match.action.value,
                AuditLog.after.op("->>")(match.after_key).in_(match.after_values),
            )
            for match in matches
        ]
        return (
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.actor_user_id == actor_user_id,
                AuditLog.created_at >= since,
                or_(*taken),
            )
        )

    @staticmethod
    def count_all_since(
        since: datetime | ColumnElement[datetime], actions: Sequence[AuditAction]
    ) -> Select[int]:
        """How many rows of ANY actor are one of `actions` from `since` on, as a statement for
        another module's query: a number, never a row (#818: the emails the support replies
        sent today, whatever staff member sent them)."""
        return (
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.created_at >= since,
                AuditLog.action.in_([action.value for action in actions]),
            )
        )

    @staticmethod
    def count_by_actor_since(
        actor_user_id: uuid.UUID,
        since: datetime | ColumnElement[datetime],
        actions: Sequence[AuditAction],
    ) -> Select[int]:
        """How many rows of this actor are one of `actions` from `since` on, as a statement for
        another module's query: a number, never a row (#829: the emails one staff member's
        support replies sent today)."""
        return (
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.actor_user_id == actor_user_id,
                AuditLog.created_at >= since,
                AuditLog.action.in_([action.value for action in actions]),
            )
        )

    async def entries(
        self, rows: AuditRows, *, limit: int, before: Before | None
    ) -> list[AuditEntry]:
        """Up to `limit` of the rows `rows` takes, the last written first, strictly before the
        cursor's row. The rows from before the numbers (#981) are the oldest, by (created_at,
        id) among themselves. One statement."""
        after = AuditLog.after.op("->>")
        statement = (
            select(
                AuditLog.id,
                AuditLog.created_at,
                AuditLog.actor_user_id,
                AuditLog.action,
                AuditLog.entity_type,
                AuditLog.entity_id,
                AuditLog.reason,
                func.coalesce(after("status"), after("verification_status")),
                after("pro_id"),
            )
            .where(*_taken_by(rows))
            .limit(limit)
        )
        if rows.actor_user_id is not None:
            # The person first, which changes no page: it has Postgres read their rows by
            # (person, place), ix_audit_log_actor_user_id_written_order. By place alone it walks
            # everyone's newer rows to reach those of someone who left (#727: 34 ms against 0.3
            # in a log of 250,000 rows, and more as it grows).
            statement = statement.order_by(AuditLog.actor_user_id.desc())
        place = func.coalesce(AuditLog.written_order, _UNNUMBERED)
        position = (place, AuditLog.created_at, AuditLog.id)
        statement = statement.order_by(*(column.desc() for column in position))
        if before is not None:
            statement = statement.where(tuple_(*position) < tuple_(_place_of(before[1]), *before))
        return [
            AuditEntry(
                id=row[0],
                created_at=row[1],
                actor_user_id=row[2],
                action=row[3],
                entity_type=row[4],
                entity_id=row[5],
                reason=row[6],
                status=row[7],
                pro_id=_uuid_or_none(row[8]),
            )
            for row in (await self._session.execute(statement)).all()
        ]

    async def counts_by_action(self, rows: AuditRows) -> dict[str, int]:
        """How many of the rows `rows` takes hold each action; an action with none is absent.
        One statement."""
        statement = (
            select(AuditLog.action, func.count()).where(*_taken_by(rows)).group_by(AuditLog.action)
        )
        return {action: count for action, count in await self._session.execute(statement)}

    async def entities_with(
        self,
        action: AuditAction,
        entity_type: AuditEntityType,
        entity_ids: Collection[uuid.UUID],
    ) -> set[uuid.UUID]:
        """The ids among `entity_ids` with at least one row of `action`: ids, never a row
        (ix_audit_log_entity)."""
        if not entity_ids:
            return set()
        statement = select(AuditLog.entity_id).where(
            AuditLog.entity_type == entity_type.value,
            AuditLog.entity_id.in_(entity_ids),
            AuditLog.action == action.value,
        )
        return set((await self._session.scalars(statement.distinct())).all())

    @staticmethod
    def count_for_entity_since(
        entity_type: str,
        entity_id: uuid.UUID,
        since: datetime | ColumnElement[datetime],
        actions: Sequence[AuditAction],
    ) -> Select[int]:
        """How many rows about ONE entity are one of `actions` from `since` on, as a statement
        for another module's query: a number, never a row (#878: the email answers stored on one
        support ticket today). Postgres starts from the entity's rows (ix_audit_log_entity)."""
        return (
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.entity_type == entity_type,
                AuditLog.entity_id == entity_id,
                AuditLog.created_at >= since,
                AuditLog.action.in_([action.value for action in actions]),
            )
        )

    async def add(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        action: str,
        entity_type: str,
        entity_id: uuid.UUID,
        before: AuditState,
        after: AuditState,
        reason: str | None,
    ) -> None:
        """Inserts the row now (flush), so a failure surfaces before the caller commits."""
        self._session.add(
            AuditLog(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                before=dict(before),
                after=dict(after),
                reason=reason,
                # The clock now, not the transaction's start: a change that waited for
                # another's lock has the later time, as it was made later (#871).
                created_at=func.clock_timestamp(),
            )
        )
        await self._session.flush()


def _place_of(row_id: uuid.UUID) -> ColumnElement[int]:
    """The place of one row, read in the page's own statement: a cursor names its row by time and
    id alone, so the API before the numbers (#981) and the one after read each other's."""
    row = aliased(AuditLog)
    number = select(row.written_order).where(row.id == row_id).scalar_subquery()
    return func.coalesce(number, _UNNUMBERED)


def _taken_by(rows: AuditRows) -> list[ColumnElement[bool]]:
    """The conditions of a read of the log: one per field that is set."""
    taken: list[ColumnElement[bool]] = []
    if rows.actor_user_id is not None:
        # ANY of one, not `=`: Postgres drops a column it knows to be constant from an order,
        # and `entries` needs this one there.
        person = literal(rows.actor_user_id, AuditLog.actor_user_id.type)
        taken.append(AuditLog.actor_user_id == any_(array([person])))
    if rows.actions is not None:
        taken.append(AuditLog.action.in_(rows.actions))
    if rows.without_actions:
        taken.append(AuditLog.action.not_in(rows.without_actions))
    if rows.entity_type is not None:
        taken.append(AuditLog.entity_type == rows.entity_type.value)
    if rows.entity_id is not None:
        taken.append(AuditLog.entity_id == rows.entity_id)
    if rows.start is not None:
        taken.append(AuditLog.created_at >= rows.start)
    if rows.end is not None:
        taken.append(AuditLog.created_at < rows.end)
    return taken


def _uuid_or_none(value: str | None) -> uuid.UUID | None:
    """An id out of `after`, whose shape nothing enforces: a row recorded by hand can hold
    anything there and can never be corrected, so it must not fail every page it is on."""
    try:
        return None if value is None else uuid.UUID(value)
    except ValueError:
        return None
