import uuid
from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.audit.types import AuditAction, AuditEntityType, AuditMatch, AuditState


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
        Postgres starts from the actor's rows (ix_audit_log_actor_user_id)."""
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
            )
        )
        await self._session.flush()
