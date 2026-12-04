"""Worker side of the profile photos' safe copies (#655): the copy task, and the cron that adds
the photos without a copy (the backfill, then each new photo) and deletes the copies of photos
no longer shown. See service.py."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from typing import Any

from arq.worker import Function
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.storage import Storage
from app.modules.profile_photos.service import (
    ProfilePhotoCopies,
    ProfilePhotoRows,
    enqueue_profile_photo_sanitize,
)
from app.modules.requests.tasks import media_copy_task, run_media_copy
from app.queue import JobQueue

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def utc_now() -> datetime:
    return datetime.now(UTC)


async def sanitize_profile_photos(ctx: dict[str, Any], owner_id: str, row_ids: list[str]) -> str:
    """ARQ task: makes the safe copy of each pending photo among `row_ids` of one owner."""
    rows = ProfilePhotoRows([uuid.UUID(row_id) for row_id in row_ids])
    return await run_media_copy(ctx, owner_id, rows)


def profile_photo_sanitize_task(settings: Settings) -> Function:
    """sanitize_profile_photos as the worker registers it (app/worker.py)."""
    return media_copy_task(sanitize_profile_photos, settings)


async def copy_profile_photos(ctx: dict[str, Any], clock: Callable[[], datetime] = utc_now) -> None:
    """ARQ cron, every PROFILE_PHOTO_COPY_MINUTES: adds a pending copy for up to
    PROFILE_PHOTO_COPY_BATCH_SIZE shown photos that have none and queues each one's copy (one
    the queue misses, the media sweep queues later); then deletes up to as many copies of
    photos no longer shown that settled MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS ago (no upload of
    theirs can still land: service.py), their files first. A copy whose files the storage could
    not all delete stays for the next run. Without a storage (development) nothing is deleted.
    Nothing raises out of it; logs carry ids and counts only."""
    sessions: SessionFactory = ctx["session_factory"]
    settings: Settings = ctx["settings"]
    queue: JobQueue = ctx["redis"]
    storage: Storage | None = ctx.get("storage")
    limit = settings.profile_photo_copy_batch_size
    counts = {"added": 0, "queued": 0, "released": 0, "failed": 0}
    try:
        async with sessions() as session:
            added = await ProfilePhotoCopies(session).add_missing(limit)
            await session.commit()
        counts["added"] = len(added)
        for owner_id, row_id in added:
            try:
                await enqueue_profile_photo_sanitize(
                    queue, owner_id, [row_id], settings.job_enqueue_timeout_seconds
                )
            except (RedisError, OSError):  # TimeoutError is an OSError
                counts["failed"] += 1
                logger.error("profile_photo_copy_enqueue_failed", extra={"photo_id": str(row_id)})
                continue
            counts["queued"] += 1
        if storage is not None:
            settle = timedelta(seconds=settings.media_sanitize_job_timeout_seconds)
            counts["released"] = await _release(sessions, storage, clock() - settle, limit, counts)
    # A batch that cannot be read or written, or a storage that does not answer, ends the run;
    # the next one reads it again. By class only: a database error's text can hold SQL literals.
    except Exception as error:  # noqa: BLE001
        logger.error("profile_photo_copies_unavailable", extra={"error": type(error).__name__})
    finally:
        logger.info("profile_photo_copies_run", extra={"counts": counts})


async def _release(
    sessions: SessionFactory,
    storage: Storage,
    settled_before: datetime,
    limit: int,
    counts: dict[str, int],
) -> int:
    """Deletes the files, then the rows, of up to `limit` copies of photos no longer shown that
    settled before `settled_before`."""
    async with sessions() as session:
        unused = await ProfilePhotoCopies(session).unused(settled_before, limit)
    if not unused:
        return 0
    keys = [key for _, row_keys in unused for key in row_keys]
    result = await asyncio.to_thread(storage.delete_many, keys)
    if result.failed:
        counts["failed"] += result.failed
        logger.error("profile_photo_copy_delete_failed", extra={"failed": result.failed})
        return 0
    async with sessions() as session:
        released = await ProfilePhotoCopies(session).forget([row_id for row_id, _ in unused])
        await session.commit()
    return released
