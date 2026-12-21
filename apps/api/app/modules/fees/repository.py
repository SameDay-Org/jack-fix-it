import uuid
from collections.abc import Collection
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.fees.models import ProFeeTier


class FeeTierRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_tier(self, pro_id: uuid.UUID, periods: Collection[date]) -> ProFeeTier | None:
        """The pro's row whose period_start is the newest among `periods`, or None."""
        statement = (
            select(ProFeeTier)
            .where(ProFeeTier.pro_id == pro_id, ProFeeTier.period_start.in_(periods))
            .order_by(ProFeeTier.period_start.desc())
            .limit(1)
        )
        return (await self._session.scalars(statement)).one_or_none()
