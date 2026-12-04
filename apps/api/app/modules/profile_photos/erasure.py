"""The profile photos' part of an account deletion (#97): the copies of the account's photos go
at once, so nothing serves them; the caller deletes their files from storage (accounts.cleanup),
and for a copy still being made, every key it can get."""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.media.safe_status import MediaSafeStatus
from app.modules.profile_photos.repository import ProfilePhotoCopyRepository
from app.modules.profile_photos.service import copy_keys


@dataclass(frozen=True)
class ErasedCopies:
    keys: list[str]
    # A copy was still being made: it may upload after the deletion commits.
    copy_in_flight: bool


async def erase_profile_photo_copies(session: AsyncSession, owner_id: uuid.UUID) -> ErasedCopies:
    rows = await ProfilePhotoCopyRepository(session).delete_owned(owner_id)
    return ErasedCopies(
        keys=[key for row_id, safe_key, _ in rows for key in copy_keys(row_id, safe_key)],
        copy_in_flight=any(status is MediaSafeStatus.PENDING for _, _, status in rows),
    )
