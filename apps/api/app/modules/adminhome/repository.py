"""The home board's one statement of its own (#777). It names no table: each number is a
statement the module that owns the table builds (ADR 0003), read here together."""

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession


class HomeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def own_numbers(self, claimed: Select[int], resolved: Select[int]) -> tuple[int, int]:
        """The reader's two numbers that no card holds, in one statement: `claimed` (the
        requests module's count) and `resolved` (the audit log's)."""
        row = (
            await self._session.execute(
                select(claimed.scalar_subquery(), resolved.scalar_subquery())
            )
        ).one()
        return int(row[0] or 0), int(row[1] or 0)
