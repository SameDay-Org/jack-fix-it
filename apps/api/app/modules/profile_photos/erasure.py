"""The profile photos' part of an account deletion (#97): the copies of the account's photos go
at once, so nothing serves them; the caller deletes their files from storage (accounts.cleanup),
and for a row without a safe key, every key its copy can get.

Any copy row counts as a copy in flight: a copy's upload runs in a thread a timeout cannot
stop, which may land after its row settled, ready or failed (#655 round 2). So the files' last
pass waits MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS, as for a copy still pending."""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.profile_photos.repository import ProfilePhotoCopyRepository
from app.modules.profile_photos.service import copy_keys


@dataclass(frozen=True)
class ErasedCopies:
    keys: list[str]
    # A copy's upload may still land after the deletion commits: any row the account had.
    copy_in_flight: bool


async def erase_profile_photo_copies(session: AsyncSession, owner_id: uuid.UUID) -> ErasedCopies:
    rows = await ProfilePhotoCopyRepository(session).delete_owned(owner_id)
    return ErasedCopies(
        keys=[key for row_id, safe_key in rows for key in copy_keys(row_id, safe_key)],
        copy_in_flight=bool(rows),
    )
