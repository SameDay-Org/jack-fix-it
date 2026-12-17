"""Profile photos' safe copies (#655). `photos` is a subquery of the photos the other party of a
job may be shown, as service.shown_photos() builds it: columns owner_id and file_key."""

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import Subquery, delete, exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.media.safe_status import MediaSafeStatus
from app.modules.profile_photos.models import ProfilePhotoCopy


class ProfilePhotoCopyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_missing(self, photos: Subquery, limit: int) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """A pending row for each of `photos` that has none yet, at most `limit`: (owner id, row
        id) of those added. A key another run adds meanwhile is skipped."""
        missing = (
            select(photos.c.owner_id, photos.c.file_key)
            .where(
                photos.c.file_key.is_not(None),
                ~exists().where(ProfilePhotoCopy.file_key == photos.c.file_key),
            )
            .limit(limit)
        )
        statement = (
            insert(ProfilePhotoCopy)
            .from_select(["owner_id", "file_key"], missing)
            .on_conflict_do_nothing(index_elements=["file_key"])
            .returning(ProfilePhotoCopy.owner_id, ProfilePhotoCopy.id)
        )
        return [(owner, row) for owner, row in await self._session.execute(statement)]

    async def ready_safe_keys(self, photos: Subquery) -> dict[uuid.UUID, str]:
        """owner id -> the safe key of each of `photos` whose copy is ready."""
        statement = (
            select(photos.c.owner_id, ProfilePhotoCopy.safe_key)
            .select_from(photos)
            .join(ProfilePhotoCopy, ProfilePhotoCopy.file_key == photos.c.file_key)
            .where(
                ProfilePhotoCopy.safe_status == MediaSafeStatus.READY,
                ProfilePhotoCopy.safe_key.is_not(None),
            )
        )
        return {
            owner: key for owner, key in await self._session.execute(statement) if key is not None
        }

    async def unused(
        self, photos: Subquery, settled_before: datetime, limit: int
    ) -> list[tuple[uuid.UUID, str | None]]:
        """(row id, safe key) of the copies of keys no longer among `photos` (a photo replaced
        or removed, an account deleted) that settled (ready or failed) before `settled_before`,
        oldest first, at most `limit`. A pending one, or one settled since, is left: its copy's
        upload may still land (see service.unused)."""
        statement = (
            select(ProfilePhotoCopy.id, ProfilePhotoCopy.safe_key)
            .where(
                ProfilePhotoCopy.safe_status != MediaSafeStatus.PENDING,
                ProfilePhotoCopy.updated_at < settled_before,
                ~exists().where(photos.c.file_key == ProfilePhotoCopy.file_key),
            )
            .order_by(ProfilePhotoCopy.created_at, ProfilePhotoCopy.id)
            .limit(limit)
        )
        return [(row, key) for row, key in await self._session.execute(statement)]

    async def delete(self, row_ids: Collection[uuid.UUID]) -> int:
        statement = (
            delete(ProfilePhotoCopy)
            .where(ProfilePhotoCopy.id.in_(row_ids))
            .returning(ProfilePhotoCopy.id)
            .execution_options(synchronize_session=False)
        )
        return len((await self._session.scalars(statement)).all())

    async def delete_owned(self, owner_id: uuid.UUID) -> list[tuple[uuid.UUID, str | None]]:
        """Deletes every copy of the owner's photos: (row id, safe key) of each."""
        statement = (
            delete(ProfilePhotoCopy)
            .where(ProfilePhotoCopy.owner_id == owner_id)
            .returning(ProfilePhotoCopy.id, ProfilePhotoCopy.safe_key)
            .execution_options(synchronize_session=False)
        )
        return [(row, key) for row, key in await self._session.execute(statement)]

    async def stale_pending(
        self, before: datetime, limit: int
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(owner id, row id) of the copies still pending that were added before `before`
        (#473), oldest first, at most `limit`."""
        statement = (
            select(ProfilePhotoCopy.owner_id, ProfilePhotoCopy.id)
            .where(
                ProfilePhotoCopy.safe_status == MediaSafeStatus.PENDING,
                ProfilePhotoCopy.created_at < before,
            )
            .order_by(ProfilePhotoCopy.created_at, ProfilePhotoCopy.id)
            .limit(limit)
        )
        return [(owner, row) for owner, row in await self._session.execute(statement)]

    async def pending(
        self, owner_id: uuid.UUID, row_ids: Collection[uuid.UUID]
    ) -> list[ProfilePhotoCopy]:
        """Those of the owner's rows `row_ids` still without a safe copy, oldest first."""
        statement = (
            select(ProfilePhotoCopy)
            .where(
                ProfilePhotoCopy.owner_id == owner_id,
                ProfilePhotoCopy.id.in_(row_ids),
                ProfilePhotoCopy.safe_status == MediaSafeStatus.PENDING,
            )
            .order_by(ProfilePhotoCopy.created_at, ProfilePhotoCopy.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def get_for_update(self, row_id: uuid.UUID) -> ProfilePhotoCopy | None:
        """One row, locked until the transaction ends, as the last writer left it."""
        statement = (
            select(ProfilePhotoCopy)
            .where(ProfilePhotoCopy.id == row_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def fail_pending(self, row_ids: Collection[uuid.UUID]) -> list[uuid.UUID]:
        """Marks those of the rows still pending failed; the ids it changed."""
        statement = (
            update(ProfilePhotoCopy)
            .where(
                ProfilePhotoCopy.id.in_(row_ids),
                ProfilePhotoCopy.safe_status == MediaSafeStatus.PENDING,
            )
            .values(safe_status=MediaSafeStatus.FAILED)
            .returning(ProfilePhotoCopy.id)
            .execution_options(synchronize_session=False)
        )
        return list((await self._session.scalars(statement)).all())
