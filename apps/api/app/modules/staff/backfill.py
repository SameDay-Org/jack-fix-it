"""The agents with no permission stored, and giving one of them the defaults (#724). Its one
caller is scripts/agent_permissions.py.

Every way to make an agent stores the defaults with the account (#723), and #723's migration
gave them to the agents of that day. An agent the API of before made while that release was going
out, after its migration ran and before its code served, has none: once the routes ask for
permissions, that agent is refused every one that does. No migration repairs it: a person
decides, agent by agent.

- An agent whose permissions an admin turned off has no row either. The audit log tells the two
  apart (`staff.set_permission` names the agent), and that one never gets the defaults here:
  what an admin took away, an admin turns on again, one by one.
- The grant is the toggle's transaction (staff.service.set_permission): the operator, an active
  admin, share-locked; the agent's users row FOR NO KEY UPDATE, so a toggle, a deactivation and a
  second grant run one after the other; then the rows and one `staff.set_permission` audit row
  (nothing before, the defaults after) in one commit. Again, it finds the rows and writes nothing.

Logs carry ids only.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    AuditAction,
    AuditEntity,
    AuditEntityType,
    Operator,
    OperatorNotAdminError,
)
from app.modules.staff.repository import StaffPermissionRepository
from app.modules.staff.types import DEFAULT_AGENT_PERMISSIONS, audited_permissions
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus

logger = logging.getLogger(__name__)

NOT_AN_AGENT = (
    "no agent has this id (an admin, a customer, a pro or a deleted account is not one); "
    "nothing changed."
)
TAKEN_AWAY = (
    "an admin turned this agent's permissions off (audit_log): turn on what they need one by "
    "one, PUT /v1/admin/agents/{id}/permissions/{permission}. Nothing changed."
)


class BackfillRefusedError(Exception):
    """Why an account does not get the defaults, in words for the operator: ids at the most."""


@dataclass(frozen=True)
class AgentWithoutPermissions:
    id: uuid.UUID
    status: UserStatus
    created_at: datetime
    # An admin turned them off: on purpose, not an account the release missed.
    taken_away: bool


def _is_agent(account: UserAccount | None) -> bool:
    return (
        account is not None
        and account.role is UserRole.AGENT
        and account.status in (UserStatus.ACTIVE, UserStatus.SUSPENDED)
    )


class PermissionBackfill:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._permissions = StaffPermissionRepository(session)
        self._users = UserService(session)
        self._audit = AuditService(session)

    async def agents_without_any(self) -> list[AgentWithoutPermissions]:
        """Every agent, active or suspended, with no permission stored, oldest first. Reads
        only."""
        accounts = await self._users.staff_accounts(limit=None)
        agents = [account for account in accounts if _is_agent(account)]
        granted = await self._permissions.granted_for([agent.id for agent in agents])
        without = [agent for agent in agents if agent.id not in granted]
        taken_away = await self._set_by_an_admin([agent.id for agent in without])
        return [
            AgentWithoutPermissions(
                id=agent.id,
                status=agent.status,
                created_at=agent.created_at,
                taken_away=agent.id in taken_away,
            )
            for agent in without
        ]

    async def needs_defaults(self, agent_id: uuid.UUID) -> bool:
        """True for an agent with no permission stored; False when they have one already
        (nothing to do). BackfillRefusedError for an account that is not an agent, and for an
        agent whose permissions an admin turned off. Reads only."""
        if not _is_agent(await self._users.get_by_id(agent_id)):
            raise BackfillRefusedError(NOT_AN_AGENT)
        if await self._permissions.granted(agent_id):
            return False
        if await self._set_by_an_admin([agent_id]):
            raise BackfillRefusedError(TAKEN_AWAY)
        return True

    async def grant_defaults(self, agent_id: uuid.UUID, operator: Operator) -> bool:
        """Gives the agent the defaults, audited, and commits: True when it did, False when
        there was nothing to do. Everything `needs_defaults` checks is checked again under the
        agent's lock. OperatorNotAdminError when the operator is not an active admin now."""
        # Refused before the row is asked for: the operator's own row is share-locked below, and
        # a run that named another admin would wait on theirs (PR #877).
        if not _is_agent(await self._users.get_by_id(agent_id)):
            raise BackfillRefusedError(NOT_AN_AGENT)
        if not await self._audit.active_admin(operator.user_id):
            raise OperatorNotAdminError
        credentials = await self._users.get_for_status_change(agent_id)
        if credentials is None or not _is_agent(credentials.account):
            raise BackfillRefusedError(NOT_AN_AGENT)
        if not await self.needs_defaults(agent_id):
            await self._session.commit()  # nothing changed: only the locks go
            return False
        await self._permissions.add_missing(agent_id, DEFAULT_AGENT_PERMISSIONS, operator.user_id)
        await self._audit.record(
            operator,
            AuditAction.STAFF_SET_PERMISSION,
            AuditEntity(AuditEntityType.USER, agent_id),
            {"permissions": audited_permissions(frozenset())},
            {"permissions": audited_permissions(DEFAULT_AGENT_PERMISSIONS)},
        )
        await self._session.commit()
        logger.info(
            "staff_default_permissions_granted",
            extra={"user_id": str(agent_id), "admin_id": str(operator.user_id)},
        )
        return True

    async def _set_by_an_admin(self, agent_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        return await self._audit.entities_with(
            AuditAction.STAFF_SET_PERMISSION, AuditEntityType.USER, agent_ids
        )
