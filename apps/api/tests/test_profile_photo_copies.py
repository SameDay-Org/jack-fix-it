"""Profile photos' privacy-safe copies (#655, Cesar 2026-12-04): the other party of a job is shown
a profile photo only as its copy, under an opaque key with no user id, metadata stripped. The
worker's cron adds the copy of each shown photo (the backfill, then each new one), the request
media's copier makes it, the media sweep queues again one left pending, and the cron deletes the
copies of photos no longer shown; an account deletion erases its copies."""

import io
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from PIL import Image
from redis.exceptions import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.storage import DeleteResult
from app.modules.media.resweep import requeue_stale_media_copies
from app.modules.media.safe_status import MediaSafeStatus
from app.modules.profile_photos.erasure import erase_profile_photo_copies
from app.modules.profile_photos.models import ProfilePhotoCopy
from app.modules.profile_photos.tasks import copy_profile_photos, sanitize_profile_photos
from app.modules.pros.models import ProProfile
from app.modules.requests.media_copies import safe_key_for
from app.modules.users.models import User
from app.modules.users.types import UserStatus
from tests.conftest import make_settings
from tests.job_world import JobWorld, Pro, build_world
from tests.test_dispatch import sessions_of
from tests.test_media_copies import SAFE_KEY, MemoryStorage, ctx, gps_jpeg
from tests.test_media_resweep import MemoryStore, later, sweep_ctx
from tests.test_requests_api import RecordingQueue

READY, PENDING, FAILED = MediaSafeStatus.READY, MediaSafeStatus.PENDING, MediaSafeStatus.FAILED
# Every extension an image's copy can have (media.sanitize): a profile photo is an image.
COPY_EXTENSIONS = (".jpg", ".png", ".webp")


def candidate_keys(row_id: uuid.UUID) -> set[str]:
    """Every key a row's copy can get, when the row names none (one still being made, or one a
    failed try uploaded after all)."""
    return {safe_key_for(row_id, extension) for extension in COPY_EXTENSIONS}


@dataclass
class DeletingStorage(MemoryStorage):
    """The copier's storage, plus the cron's deletes: each recorded; a key in `undeletable` is
    reported failed and stays."""

    deleted: list[list[str]] = field(default_factory=list)
    undeletable: set[str] = field(default_factory=set)

    def delete_many(self, keys: Sequence[str]) -> DeleteResult:
        self.deleted.append(list(keys))
        failed = set(keys) & self.undeletable
        for key in set(keys) - failed:
            self.objects.pop(key, None)
        return DeleteResult(deleted=len(set(keys) - failed), failed=len(failed))


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


def original_key(owner_id: uuid.UUID) -> str:
    return f"u/{owner_id}/profile_photo/{uuid.uuid4().hex}.jpg"


async def set_account_photo(session: AsyncSession, user_id: uuid.UUID) -> str:
    """The account's ID photo (#250): users.photo_key, the original upload."""
    key = original_key(user_id)
    await session.execute(update(User).where(User.id == user_id).values(photo_key=key))
    return key


async def set_profile_photo(session: AsyncSession, pro: Pro) -> str:
    """The pro's public profile photo: pro_profiles.photo_key, the original upload."""
    key = original_key(pro.id)
    await session.execute(
        update(ProProfile).where(ProProfile.id == pro.profile_id).values(photo_key=key)
    )
    return key


async def add_copy(
    session: AsyncSession,
    owner_id: uuid.UUID,
    status: MediaSafeStatus,
    file_key: str | None = None,
) -> ProfilePhotoCopy:
    """A copy row of `file_key` (else of a photo the owner no longer holds), as the copier
    leaves it: a ready one has its safe key, derived from its id."""
    row = ProfilePhotoCopy(owner_id=owner_id, file_key=file_key or original_key(owner_id))
    session.add(row)
    await session.flush()
    if status is READY:
        row.safe_key = safe_key_for(row.id, ".jpg")
        row.safe_content_type = "image/jpeg"
    row.safe_status = status
    await session.flush()
    return row


async def copies_of(session: AsyncSession, *owners: uuid.UUID) -> list[ProfilePhotoCopy]:
    statement = (
        select(ProfilePhotoCopy)
        .where(ProfilePhotoCopy.owner_id.in_(owners))
        .order_by(ProfilePhotoCopy.created_at, ProfilePhotoCopy.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


def cron_ctx(
    session: AsyncSession, queue: Any, storage: DeletingStorage | None = None, **settings: Any
) -> dict[str, Any]:
    return {
        "session_factory": sessions_of(session),
        "settings": make_settings(**settings),
        "redis": queue,
        "storage": storage,
    }


def jobs_of(rows: Sequence[ProfilePhotoCopy]) -> dict[str, tuple[str, tuple[object, ...]]]:
    """Each row's copy queued on its own, under a job id of its own."""
    return {
        f"sanitize-profile-photos:{row.id}": (
            "sanitize_profile_photos",
            (str(row.owner_id), [str(row.id)]),
        )
        for row in rows
    }


# The cron: the backfill, then each new photo


async def test_the_cron_adds_and_queues_the_copy_of_each_shown_photo_once(
    db_session: AsyncSession, world: JobWorld
) -> None:
    customer_key = await set_account_photo(db_session, world.customer.id)
    pro_key = await set_profile_photo(db_session, world.pro)
    # The pro's own ID photo is shown to nobody else; a deleted account's photo is never shown.
    await set_account_photo(db_session, world.pro.id)
    await set_account_photo(db_session, world.other_customer.id)
    await db_session.execute(
        update(User)
        .where(User.id == world.other_customer.id)
        .values(status=UserStatus.DELETED, deleted_at=datetime.now(UTC))
    )
    owners = (world.customer.id, world.pro.id, world.other_customer.id)
    queue = RecordingQueue()

    await copy_profile_photos(cron_ctx(db_session, queue))

    rows = await copies_of(db_session, *owners)
    assert {(row.owner_id, row.file_key, row.safe_status) for row in rows} == {
        (world.customer.id, customer_key, PENDING),
        (world.pro.id, pro_key, PENDING),
    }
    assert jobs_of(rows).items() <= queue.jobs.items()

    again = RecordingQueue()
    await copy_profile_photos(cron_ctx(db_session, again))

    assert [row.id for row in await copies_of(db_session, *owners)] == [row.id for row in rows]
    assert not jobs_of(rows).keys() & again.jobs.keys()


async def test_the_cron_adds_at_most_its_batch(db_session: AsyncSession, world: JobWorld) -> None:
    await set_account_photo(db_session, world.customer.id)
    await set_account_photo(db_session, world.other_customer.id)
    total = select(func.count()).select_from(ProfilePhotoCopy)
    before = await db_session.scalar(total)

    await copy_profile_photos(
        cron_ctx(db_session, RecordingQueue(), profile_photo_copy_batch_size=1)
    )

    assert await db_session.scalar(total) == (before or 0) + 1


async def test_a_copy_the_queue_missed_is_added_and_logged_with_its_id_only(
    db_session: AsyncSession, world: JobWorld, caplog: pytest.LogCaptureFixture
) -> None:
    key = await set_account_photo(db_session, world.customer.id)

    with caplog.at_level(logging.INFO):
        await copy_profile_photos(cron_ctx(db_session, RecordingQueue(failure=RedisError("x"))))

    [row] = await copies_of(db_session, world.customer.id)
    assert row.safe_status is PENDING  # the media sweep queues it later
    missed = [r for r in caplog.records if r.getMessage() == "profile_photo_copy_enqueue_failed"]
    assert str(row.id) in [vars(record)["photo_id"] for record in missed]
    for record in caplog.records:
        assert key not in str(vars(record))
        assert str(world.customer.id) not in str(vars(record))


# The copy: an opaque key, metadata stripped


async def test_the_copy_is_opaque_and_stripped(db_session: AsyncSession, world: JobWorld) -> None:
    key = await set_account_photo(db_session, world.customer.id)
    storage = DeletingStorage()
    storage.objects[key] = gps_jpeg()
    await copy_profile_photos(cron_ctx(db_session, RecordingQueue()))
    [row] = await copies_of(db_session, world.customer.id)

    result = await sanitize_profile_photos(
        ctx(db_session, storage, 1), str(world.customer.id), [str(row.id)]
    )

    assert result == "ready=1 failed=0 waiting=0 deferred=0"
    [row] = await copies_of(db_session, world.customer.id)
    assert (row.safe_status, row.safe_key) == (READY, safe_key_for(row.id, ".jpg"))
    assert row.safe_key is not None
    assert SAFE_KEY.fullmatch(row.safe_key)
    assert str(world.customer.id) not in row.safe_key
    assert world.customer.id.hex not in row.safe_key
    copy = Image.open(io.BytesIO(storage.objects[row.safe_key]))
    assert dict(copy.getexif()) == {}
    assert storage.objects[key] == gps_jpeg()  # the original stays, for its owner (expand only)


# Releasing the copies of photos no longer shown


async def test_the_copies_of_photos_no_longer_shown_go_files_first(
    db_session: AsyncSession, world: JobWorld
) -> None:
    replaced = await add_copy(db_session, world.customer.id, READY)
    failed = await add_copy(db_session, world.customer.id, FAILED)
    copying = await add_copy(db_session, world.customer.id, PENDING)
    current_key = await set_account_photo(db_session, world.customer.id)
    current = await add_copy(db_session, world.customer.id, READY, current_key)
    storage = DeletingStorage()

    await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), storage))

    [deleted] = storage.deleted
    assert {replaced.safe_key, *candidate_keys(failed.id)} <= set(deleted)
    assert not {current.safe_key, *candidate_keys(copying.id)} & set(deleted)
    # A copy still being made waits until it settles; the shown photo's copy stays.
    remaining = {row.id for row in await copies_of(db_session, world.customer.id)}
    assert remaining == {copying.id, current.id}


async def test_a_copy_whose_file_the_storage_kept_stays_for_the_next_run(
    db_session: AsyncSession, world: JobWorld, caplog: pytest.LogCaptureFixture
) -> None:
    replaced = await add_copy(db_session, world.customer.id, READY)
    assert replaced.safe_key is not None
    storage = DeletingStorage(undeletable={replaced.safe_key})

    with caplog.at_level(logging.ERROR):
        await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), storage))

    assert [row.id for row in await copies_of(db_session, world.customer.id)] == [replaced.id]
    assert "profile_photo_copy_delete_failed" in [r.getMessage() for r in caplog.records]


async def test_without_a_storage_nothing_is_deleted(
    db_session: AsyncSession, world: JobWorld
) -> None:
    replaced = await add_copy(db_session, world.customer.id, READY)

    await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), None))

    assert [row.id for row in await copies_of(db_session, world.customer.id)] == [replaced.id]


# The media sweep and the account deletion


async def test_the_media_sweep_queues_a_copy_left_pending(
    db_session: AsyncSession, world: JobWorld
) -> None:
    row = await add_copy(db_session, world.customer.id, PENDING)
    await db_session.commit()
    queue = RecordingQueue()

    await requeue_stale_media_copies(sweep_ctx(db_session, queue, MemoryStore()), clock=later)

    assert jobs_of([row]).items() <= queue.jobs.items()


async def test_the_erasure_deletes_the_owners_copies_and_names_every_key(
    db_session: AsyncSession, world: JobWorld
) -> None:
    ready = await add_copy(db_session, world.customer.id, READY)
    copying = await add_copy(db_session, world.customer.id, PENDING)
    others = await add_copy(db_session, world.pro.id, READY)

    erased = await erase_profile_photo_copies(db_session, world.customer.id)

    expected = {safe_key_for(ready.id, ".jpg"), *candidate_keys(copying.id)}
    assert sorted(erased.keys) == sorted(expected)
    assert erased.copy_in_flight is True
    assert await copies_of(db_session, world.customer.id) == []
    assert [row.id for row in await copies_of(db_session, world.pro.id)] == [others.id]
