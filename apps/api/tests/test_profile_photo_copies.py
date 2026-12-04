"""Profile photos' privacy-safe copies (#655, Cesar 2026-12-04): the other party of a job is shown
a profile photo only as its copy, under an opaque key with no user id, metadata stripped. The
worker's cron adds the copy of each shown photo (the backfill, then each new one), the request
media's copier makes it, the media sweep queues again one left pending, and the cron deletes the
copies of photos no longer shown once no upload of theirs can still land; an account deletion
erases its copies."""

import asyncio
import io
import logging
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from tests.test_media_copies import MAX_TRIES, SAFE_KEY, MemoryStorage, ctx, gps_jpeg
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


class LateUpload(DeletingStorage):
    """A copy's upload that blocks in its thread until the test lets it land: one a try's
    timeout gave up on, which no timeout can stop (#655 round 2, the Gatekeeper's probe)."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.land = threading.Event()
        self.landed = asyncio.Event()
        self._loop = asyncio.get_running_loop()

    def upload_from(self, path: Path, key: str, content_type: str) -> None:
        self.entered.set()
        self.land.wait(timeout=60)  # bounded: a failed test never leaves the thread behind
        try:
            super().upload_from(path, key, content_type)
        finally:
            self._loop.call_soon_threadsafe(self.landed.set)


def past_the_settle() -> datetime:
    """A cron run once each copy settled in the test has been settled for
    MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS: no upload of theirs can still land."""
    settle = make_settings().media_sanitize_job_timeout_seconds
    return datetime.now(UTC) + timedelta(seconds=settle + 60)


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

    await copy_profile_photos(
        cron_ctx(db_session, RecordingQueue(), storage), clock=past_the_settle
    )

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
        await copy_profile_photos(
            cron_ctx(db_session, RecordingQueue(), storage), clock=past_the_settle
        )

    assert [row.id for row in await copies_of(db_session, world.customer.id)] == [replaced.id]
    assert "profile_photo_copy_delete_failed" in [r.getMessage() for r in caplog.records]


async def test_without_a_storage_nothing_is_deleted(
    db_session: AsyncSession, world: JobWorld
) -> None:
    replaced = await add_copy(db_session, world.customer.id, READY)

    await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), None), clock=past_the_settle)

    assert [row.id for row in await copies_of(db_session, world.customer.id)] == [replaced.id]


# A copy's upload runs in a thread no timeout stops: it may land after its row settled (#655
# round 2). The row stays its record until MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS after it settled.


async def test_a_copy_uploaded_after_its_last_try_failed_is_deleted_once_settled(
    db_session: AsyncSession, world: JobWorld
) -> None:
    # The Gatekeeper's probe: the final try gives up on the upload, the photo is removed, the
    # cron runs, then the upload lands. The row still names it, until the settle has passed.
    photo = await set_account_photo(db_session, world.customer.id)
    row = await add_copy(db_session, world.customer.id, PENDING, photo)
    late_key = safe_key_for(row.id, ".jpg")
    storage = LateUpload()
    storage.objects[photo] = gps_jpeg()
    copy_ctx = ctx(db_session, storage, MAX_TRIES)
    # A try of a few seconds, as the stalled-transfer tests: only the upload blocks.
    copy_ctx["settings"] = make_settings(
        media_sanitize_timeout_seconds=1.0,
        media_sanitize_overhead_seconds=2.0,
        media_sanitize_settle_seconds=4.0,
        media_sanitize_job_timeout_seconds=15,
        media_sanitize_max_tries=1,
    )
    try:
        outcome = await sanitize_profile_photos(copy_ctx, str(world.customer.id), [str(row.id)])
        assert storage.entered.is_set(), outcome
        [failed] = await copies_of(db_session, world.customer.id)
        assert failed.safe_status is FAILED, outcome
        await db_session.execute(
            update(User).where(User.id == world.customer.id).values(photo_key=None)
        )
        await db_session.commit()

        await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), storage))
        storage.land.set()
        await asyncio.wait_for(storage.landed.wait(), 5)
        await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), storage))

        assert late_key in storage.objects  # the upload landed after the row failed
        assert [copy.id for copy in await copies_of(db_session, world.customer.id)] == [row.id]
        assert storage.deleted == []

        await copy_profile_photos(
            cron_ctx(db_session, RecordingQueue(), storage), clock=past_the_settle
        )

        assert late_key not in storage.objects
        assert await copies_of(db_session, world.customer.id) == []
    finally:
        storage.land.set()
        if storage.entered.is_set():
            await asyncio.wait_for(storage.landed.wait(), 5)


async def test_a_copy_settled_long_ago_goes_and_one_settled_now_waits(
    db_session: AsyncSession, world: JobWorld
) -> None:
    long_settled = await add_copy(db_session, world.customer.id, READY)
    failing = await add_copy(db_session, world.customer.id, PENDING)
    await db_session.execute(
        update(ProfilePhotoCopy)
        .where(ProfilePhotoCopy.id.in_([long_settled.id, failing.id]))
        .values(updated_at=datetime.now(UTC) - timedelta(hours=2))
    )
    # Its last try fails it now (its original never arrived): its window starts again.
    outcome = await sanitize_profile_photos(
        ctx(db_session, DeletingStorage(), MAX_TRIES), str(world.customer.id), [str(failing.id)]
    )
    assert outcome == "ready=0 failed=1 waiting=0 deferred=0"
    storage = DeletingStorage()

    await copy_profile_photos(cron_ctx(db_session, RecordingQueue(), storage))

    assert storage.deleted == [[long_settled.safe_key]]
    assert [row.id for row in await copies_of(db_session, world.customer.id)] == [failing.id]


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


async def test_the_erasure_waits_for_a_ready_copy_too(
    db_session: AsyncSession, world: JobWorld
) -> None:
    # A ready copy's earlier try may still upload (#655 round 2); an account without copies
    # has nothing in flight.
    await add_copy(db_session, world.customer.id, READY)

    erased = await erase_profile_photo_copies(db_session, world.customer.id)
    none = await erase_profile_photo_copies(db_session, world.other_customer.id)

    assert erased.copy_in_flight is True
    assert (none.keys, none.copy_in_flight) == ([], False)
