"""The permissions of the agents the tests make (#724).

Every way the API makes an agent stores the ones a new agent starts with (#723), so a test's
agent has them too; a test about permissions says which ones it wants."""

import uuid
from collections.abc import Collection

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.staff.models import StaffPermission
from app.modules.staff.types import DEFAULT_AGENT_PERMISSIONS, Permission


async def grant(
    session: AsyncSession,
    *agent_ids: uuid.UUID,
    permissions: Collection[Permission] = DEFAULT_AGENT_PERMISSIONS,
) -> None:
    """Stores `permissions` for each agent, in the caller's transaction."""
    session.add_all(
        StaffPermission(user_id=agent_id, permission=permission)
        for agent_id in agent_ids
        for permission in permissions
    )
    await session.flush()


async def revoke_all(session: AsyncSession, *agent_ids: uuid.UUID) -> None:
    """Takes every permission of these agents away: before a real-commit test deletes them, or
    for a test that wants an agent with none."""
    await session.execute(delete(StaffPermission).where(StaffPermission.user_id.in_(agent_ids)))
