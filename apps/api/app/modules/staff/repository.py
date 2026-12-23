import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import CompoundSelect, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.staff.models import StaffInvite


def _never_accepted(user_ids: Collection[uuid.UUID] | None = None) -> CompoundSelect[uuid.UUID]:
    """The ids of the accounts that were invited and never accepted an invite, among `user_ids`
    (every account when None): the invited ones less those with an accepted invite."""
    invited = select(StaffInvite.user_id)
    accepted = select(StaffInvite.user_id).where(StaffInvite.accepted_at.is_not(None))
    if user_ids is not None:
        invited = invited.where(StaffInvite.user_id.in_(user_ids))
        accepted = accepted.where(StaffInvite.user_id.in_(user_ids))
    return invited.except_(accepted)


class StaffInviteRepository:
    """Queries only: staff_invites. Writers lock the agent's users row before any of these
    locking reads (the module's lock order)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, invite: StaffInvite) -> StaffInvite:
        """Inserts the invite and reads back what Postgres set (id, timestamps)."""
        self._session.add(invite)
        await self._session.flush()
        await self._session.refresh(invite)
        return invite

    async def by_digest(self, token_hash: str) -> StaffInvite | None:
        """The invite with this token digest, unlocked: the accept finds the account with it,
        locks the account, then reads the invite again (by_digest_for_update)."""
        statement = select(StaffInvite).where(StaffInvite.token_hash == token_hash)
        return (await self._session.scalars(statement)).one_or_none()

    async def by_digest_for_update(self, token_hash: str) -> StaffInvite | None:
        """The invite as last committed, its row locked until the transaction ends."""
        statement = (
            select(StaffInvite)
            .where(StaffInvite.token_hash == token_hash)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def latest_for_user_for_update(self, user_id: uuid.UUID) -> StaffInvite | None:
        """The agent's newest invite, its row locked until the transaction ends."""
        statement = (
            select(StaffInvite)
            .where(StaffInvite.user_id == user_id)
            .order_by(StaffInvite.created_at.desc(), StaffInvite.id.desc())
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def latest_for_users(
        self, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, StaffInvite]:
        """The newest invite of each of these accounts that has one."""
        statement = (
            select(StaffInvite)
            .where(StaffInvite.user_id.in_(user_ids))
            .distinct(StaffInvite.user_id)
            .order_by(StaffInvite.user_id, StaffInvite.created_at.desc(), StaffInvite.id.desc())
            .execution_options(populate_existing=True)
        )
        return {invite.user_id: invite for invite in await self._session.scalars(statement)}

    async def created_since(self, user_id: uuid.UUID, since: datetime) -> list[datetime]:
        """When each invite made for the agent at or after `since` was created, oldest first."""
        statement = (
            select(StaffInvite.created_at)
            .where(StaffInvite.user_id == user_id, StaffInvite.created_at >= since)
            .order_by(StaffInvite.created_at)
        )
        return list(await self._session.scalars(statement))

    async def accept(self, invite_id: uuid.UUID, now: datetime) -> bool:
        """Sets accepted_at once: True when this call did it (the invite was still open)."""
        result = await self._session.execute(
            update(StaffInvite)
            .where(
                StaffInvite.id == invite_id,
                StaffInvite.accepted_at.is_(None),
                StaffInvite.revoked_at.is_(None),
            )
            .values(accepted_at=now)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE

    async def revoke(self, invite_id: uuid.UUID, now: datetime) -> bool:
        """Sets revoked_at once: True when this call did it (the invite was still open)."""
        result = await self._session.execute(
            update(StaffInvite)
            .where(
                StaffInvite.id == invite_id,
                StaffInvite.accepted_at.is_(None),
                StaffInvite.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE

    async def revoke_open_for_user(self, user_id: uuid.UUID, now: datetime) -> uuid.UUID | None:
        """Revokes the agent's open invite, if any (at most one: uq_staff_invites_open_user),
        and returns its id: a deactivation kills the link (#722)."""
        statement = (
            update(StaffInvite)
            .where(
                StaffInvite.user_id == user_id,
                StaffInvite.accepted_at.is_(None),
                StaffInvite.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .returning(StaffInvite.id)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def never_accepted(self, user_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        """The accounts among `user_ids` that were invited and never accepted an invite: their
        password is one nobody knows (#721), so they are not a team member yet and the password
        reset must not serve them (#722). An account with no invite (made by the CLI) or with an
        accepted one is not among them."""
        if not user_ids:
            return set()
        return set((await self._session.scalars(_never_accepted(user_ids))).all())

    @staticmethod
    def never_accepted_ids() -> CompoundSelect[uuid.UUID]:
        """`never_accepted` over every account, as a statement for another module's query
        (#736: the support chat's badge counts in one statement)."""
        return _never_accepted()
