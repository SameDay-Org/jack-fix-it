"""Profile photos as the other party of a job sees them (#655, Cesar 2026-12-04): only as a
privacy-safe copy, never the original upload, whose key (u/<user_id>/profile_photo/...) would
give them the owner's account id in the URL.

- Which photos: a pro's profile photo (pro_profiles.photo_key), shown to their customers, and a
  customer's ID photo (users.photo_key, #250), shown to their pros; never a deleted account's.
- Each gets a row here and its copy from the request media's copier (#173): metadata stripped
  (EXIF, GPS), uploaded under an opaque key derived from the row's id (m/<32 hex><ext>).
- The worker's copy_profile_photos cron (tasks.py) adds the rows of photos that have none (the
  backfill of existing photos first, then each new one) and queues their copies; the media
  sweep (app.modules.media.resweep) queues again those left pending. The same cron deletes the
  copies of photos no longer in use (replaced, removed, an account deleted), once nothing can
  write them any more: a copy's upload runs in a thread a timeout cannot stop, which may land
  after its row settled (ready, or failed by the last try). So a row is the copy's record until
  MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS after it settled (the bound the account deletion waits for
  a copy too, #590): then its files go, every key it can have, and the row after them
  (#655 round 2).
- A job's views and its chat sign the ready copy only (uploads.party_photos); until it is ready
  the photo is null. The owner is still shown their original (expand only).

Logs carry ids only: never a key (an original's names its owner).
"""

import uuid
from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from typing import Final

from sqlalchemy import Select, Subquery
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.media.safe_status import MediaSafeStatus
from app.modules.media.sanitize import IMAGE_OUTPUTS
from app.modules.profile_photos.repository import ProfilePhotoCopyRepository
from app.modules.pros.service import ProService
from app.modules.requests.media_copies import safe_key_for
from app.modules.users.service import UserService
from app.queue import JobQueue, enqueue

SANITIZE_PROFILE_PHOTOS_TASK: Final = "sanitize_profile_photos"
# Every extension a copy can have: a profile photo is an image (uploads.keys).
_COPY_EXTENSIONS: Final = tuple(sorted({output.extension for output in IMAGE_OUTPUTS.values()}))


def shown_photos() -> Subquery:
    """Every photo the other party of a job may be shown (owner_id, file_key), as a subquery:
    pros' profile photos and customers' ID photos, deleted accounts left out."""
    return UserService.customer_photos().union_all(ProService.profile_photos()).subquery()


def copy_keys(row_id: uuid.UUID, safe_key: str | None) -> list[str]:
    """The storage keys a row's copy may have: its safe key, or without one every key its copy
    can get (one still being made, or one a failed try uploaded after all)."""
    if safe_key is not None:
        return [safe_key]
    return [safe_key_for(row_id, extension) for extension in _COPY_EXTENSIONS]


class ProfilePhotoRows:
    """One owner's photos, for the safe-copy copier (requests.media_copies.MediaRows)."""

    parent_field = "photo_owner_id"

    def __init__(self, row_ids: Collection[uuid.UUID]) -> None:
        self._row_ids = frozenset(row_ids)

    async def pending(
        self, session: AsyncSession, parent_id: uuid.UUID
    ) -> list[tuple[uuid.UUID, str]]:
        rows = await ProfilePhotoCopyRepository(session).pending(parent_id, self._row_ids)
        return [(row.id, row.file_key) for row in rows]

    async def mark_ready(
        self, session: AsyncSession, row_id: uuid.UUID, safe_key: str, content_type: str
    ) -> bool:
        row = await ProfilePhotoCopyRepository(session).get_for_update(row_id)
        if row is None or row.safe_status != MediaSafeStatus.PENDING:
            return False
        row.safe_key = safe_key
        row.safe_content_type = content_type
        row.safe_status = MediaSafeStatus.READY
        return True

    async def fail_pending(
        self, session: AsyncSession, row_ids: Sequence[uuid.UUID]
    ) -> list[uuid.UUID]:
        return await ProfilePhotoCopyRepository(session).fail_pending(row_ids)


async def stale_pending_profile_photos(
    session: AsyncSession, before: datetime, limit: int
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(owner id, row id) of the copies still pending since before `before`, oldest first: for
    the sweep (app.modules.media.resweep, #473)."""
    return await ProfilePhotoCopyRepository(session).stale_pending(before, limit)


async def enqueue_profile_photo_sanitize(
    queue: JobQueue, owner_id: uuid.UUID, row_ids: Sequence[uuid.UUID], timeout_seconds: float
) -> bool:
    """Queues sanitize_profile_photos for the owner's rows (after their commit), named after the
    first row: a repeated queue of the same row while it runs is a no-op. An empty batch queues
    nothing (False)."""
    if not row_ids:
        return False
    return await enqueue(
        queue,
        SANITIZE_PROFILE_PHOTOS_TASK,
        str(owner_id),
        [str(row_id) for row_id in row_ids],
        job_id=f"sanitize-profile-photos:{row_ids[0]}",
        timeout_seconds=timeout_seconds,
    )


class ProfilePhotoCopies:
    def __init__(self, session: AsyncSession) -> None:
        self._copies = ProfilePhotoCopyRepository(session)

    async def of_pros(self, user_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        """user id -> the safe key of each pro's profile photo whose copy is ready, in one query
        (none without ids). The caller decides who may see it."""
        return await self._safe_keys(user_ids, ProService.profile_photos)

    async def of_customers(self, user_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        """user id -> the safe key of each customer's ID photo whose copy is ready, in one query
        (none without ids). The caller decides who may see it."""
        return await self._safe_keys(user_ids, UserService.customer_photos)

    async def _safe_keys(
        self,
        user_ids: Collection[uuid.UUID],
        photos: Callable[[Collection[uuid.UUID]], Select[uuid.UUID, str | None]],
    ) -> dict[uuid.UUID, str]:
        if not user_ids:
            return {}
        return await self._copies.ready_safe_keys(photos(user_ids).subquery())

    async def add_missing(self, limit: int) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """A pending row for up to `limit` shown photos that have none: (owner id, row id)."""
        return await self._copies.add_missing(shown_photos(), limit)

    async def unused(
        self, settled_before: datetime, limit: int
    ) -> list[tuple[uuid.UUID, list[str]]]:
        """Up to `limit` copies of photos no longer shown that settled before `settled_before`
        (no upload of theirs can still land): (row id, every storage key it can have)."""
        rows = await self._copies.unused(shown_photos(), settled_before, limit)
        return [(row_id, copy_keys(row_id, safe_key)) for row_id, safe_key in rows]

    async def forget(self, row_ids: Collection[uuid.UUID]) -> int:
        """Deletes the rows (their files already deleted); how many."""
        return await self._copies.delete(row_ids)
