import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.audit.types import AuditAction, AuditMatch, AuditState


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
        Postgres reads the actor's rows from `since` on and no older one
        (ix_audit_log_actor_user_id_created_at, #795)."""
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

    async def add(
        self,
        *,
        actor_user_id: uuid.UUID,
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
