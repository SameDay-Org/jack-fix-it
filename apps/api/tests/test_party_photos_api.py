"""The other party's photo on the job screens and in the chat (Cesar, 2026-12-03, client-pro
fixes item 5): QuotePro.photo_url on the customer's job, ProJob.customer_photo_url on the pro's,
ChatMessageOut.sender_photo_url in the thread. Each is a presigned GET URL of the photo's
privacy-safe copy (#655, Cesar 2026-12-04: no user id in the URL): the pro's profile photo, the
customer's ID photo. Null until the copy is ready.

Who sees what does not change: only the job's two parties get a URL, and before payment (the
quote list, the pro's public profile) the pro's photo stays null.
"""

import logging
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
import pytest
from botocore.exceptions import NoCredentialsError
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.storage import PresignedUpload, Storage
from app.modules.addresses.models import Address
from app.modules.chat.models import JobMessage
from app.modules.jobs.models import JobStatus
from app.modules.media.safe_status import MediaSafeStatus
from app.modules.requests.media_copies import safe_key_for
from app.modules.uploads.party_photos import PartyPhotoSigner
from app.modules.users.models import User
from app.modules.users.types import UserStatus
from tests.conftest import TEST_STORAGE_SETTINGS, make_settings
from tests.job_world import (
    JobWorld,
    Party,
    Pro,
    build_world,
    job_row,
    make_accepted_request,
    make_job,
)
from tests.job_world import record_pushes as record_job_pushes
from tests.test_profile_photo_copies import add_copy, set_account_photo, set_profile_photo
from tests.test_requests_api import RecordingQueue

TTL = 321
NOT_FOUND = {"error": {"code": "not_found", "message": "Resource not found."}}
T0 = datetime(2030, 1, 15, 15, 0, tzinfo=UTC)


@dataclass
class FakeStorage:
    gets: list[tuple[str, int]] = field(default_factory=list)

    def presign_put(
        self, key: str, content_type: str, content_length: int, expires_in: int
    ) -> PresignedUpload:  # pragma: no cover - nothing uploads here
        raise AssertionError("nothing uploads here")

    def presign_get(self, key: str, expires_in: int) -> str:
        self.gets.append((key, expires_in))
        return signed(key)


def signed(key: str) -> str:
    return f"https://storage.example.invalid/get/{key}?sig=fake"


# How the storage breaks (as in test_card_photo_rollback): S3_* unset, or an endpoint Settings
# accepts and botocore refuses while building the client (#655 round 2); and what each raises.
BROKEN_STORAGE: dict[str, tuple[dict[str, object], str]] = {
    "unconfigured": ({}, "StorageNotConfiguredError"),
    "invalid_endpoint": (
        TEST_STORAGE_SETTINGS | {"s3_endpoint_url": "invalid-endpoint"},
        "StorageMisconfiguredError",
    ),
}
broken_storage = pytest.mark.parametrize("settings", list(BROKEN_STORAGE), indirect=True)


@pytest.fixture
def settings(request: pytest.FixtureRequest) -> Settings:
    """Without S3_*, or the broken storage a test's `settings` parameter names."""
    overrides = BROKEN_STORAGE[request.param][0] if hasattr(request, "param") else {}
    return make_settings(download_url_ttl_seconds=TTL, **overrides)


def failure(settings: Settings) -> str:
    """The error type the real provider raises under these settings."""
    if settings.s3_endpoint_url is None:
        return BROKEN_STORAGE["unconfigured"][1]
    return BROKEN_STORAGE["invalid_endpoint"][1]


@pytest.fixture
def storage(app: FastAPI) -> FakeStorage:
    fake = FakeStorage()
    app.state.storage = fake  # what get_storage, behind the lazy provider, hands out
    return fake


@pytest.fixture(autouse=True)
def queue(app: FastAPI) -> RecordingQueue:
    return record_job_pushes(app)


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


async def profile_photo(
    session: AsyncSession, pro: Pro, copy: MediaSafeStatus | None = MediaSafeStatus.READY
) -> str:
    """The pro's public profile photo (ProProfileOut.photo) with its copy in `copy` (None: no
    copy yet); the key the other party is signed, its safe copy's once ready."""
    key = await set_profile_photo(session, pro)
    return await _copied(session, pro.id, key, copy)


async def account_photo(
    session: AsyncSession, party: Party, copy: MediaSafeStatus | None = MediaSafeStatus.READY
) -> str:
    """The account's ID photo (UserOut.photo, #250), as profile_photo."""
    key = await set_account_photo(session, party.id)
    return await _copied(session, party.id, key, copy)


async def _copied(
    session: AsyncSession, owner_id: uuid.UUID, key: str, copy: MediaSafeStatus | None
) -> str:
    if copy is None:
        return key
    row = await add_copy(session, owner_id, copy, key)
    return row.safe_key or key


async def delete_account(session: AsyncSession, party: Party) -> None:
    """The account marked deleted (#97) with its photo keys left in place, which the erasure
    would clear: the read alone must withhold them."""
    await session.execute(
        update(User)
        .where(User.id == party.id)
        .values(status=UserStatus.DELETED, deleted_at=datetime.now(UTC))
    )


async def seed(session: AsyncSession, job_id: uuid.UUID, sender: Party, at: datetime) -> None:
    session.add(
        JobMessage(job_id=job_id, sender_id=sender.id, body="hello", redacted=False, created_at=at)
    )
    await session.flush()


async def for_other_customer(session: AsyncSession, world: JobWorld) -> JobWorld:
    """The world as the other customer sees it: their own address, for make_job."""
    address = Address(
        user_id=world.other_customer.id,
        line1="1 Other Street",
        line2=None,
        city="Orlando",
        state="FL",
        zip_code="32801",
    )
    session.add(address)
    await session.flush()
    return replace(world, customer=world.other_customer, address_id=address.id)


def customer_job(request_id: uuid.UUID) -> str:
    return f"/v1/requests/{request_id}/job"


def pro_job(job_id: uuid.UUID) -> str:
    return f"/v1/pros/me/jobs/{job_id}"


def messages(job_id: uuid.UUID) -> str:
    return f"/v1/jobs/{job_id}/messages"


# 1. The customer's job: the pro's profile photo


async def test_customer_job_pro_has_photo_url(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, storage: FakeStorage
) -> None:
    job = await make_job(db_session, world)
    key = await profile_photo(db_session, world.pro)
    # The pro's ID photo is theirs to see: the customer is shown the profile photo.
    await account_photo(db_session, world.pro)

    response = await db_client.get(customer_job(job.request_id), headers=world.customer.headers)

    assert response.status_code == 200, response.text
    pro = response.json()["pro"]
    assert pro["photo_url"] == signed(key)
    assert pro["pro_deleted"] is False
    assert storage.gets == [(key, TTL)]


async def test_customer_job_pro_without_photo_is_null(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, storage: FakeStorage
) -> None:
    job = await make_job(db_session, world)
    await account_photo(db_session, world.pro)  # an ID photo, but no profile photo

    response = await db_client.get(customer_job(job.request_id), headers=world.customer.headers)

    assert response.status_code == 200, response.text
    assert response.json()["pro"]["photo_url"] is None
    assert storage.gets == []


# 2. The pro's job: the customer's ID photo


@pytest.mark.parametrize("has_photo", [True, False], ids=["photo", "no_photo"])
async def test_pro_job_customer_photo_url(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    storage: FakeStorage,
    has_photo: bool,
) -> None:
    first = await make_job(db_session, world)
    second = await make_job(db_session, world, start=T0)
    # The same pro's job for another customer, who has a photo of their own.
    other = await make_job(db_session, await for_other_customer(db_session, world))
    first_id, second_id, other_id = first.id, second.id, other.id
    other_key = await account_photo(db_session, world.other_customer)
    key = await account_photo(db_session, world.customer) if has_photo else None
    expected = signed(key) if key else None

    detail = await db_client.get(pro_job(first_id), headers=world.pro.headers)
    listed = await db_client.get("/v1/pros/me/jobs", headers=world.pro.headers)

    assert detail.status_code == 200, detail.text
    assert detail.json()["customer_photo_url"] == expected
    assert listed.status_code == 200, listed.text
    items = {item["id"]: item["customer_photo_url"] for item in listed.json()["items"]}
    assert items == {
        str(first_id): expected,
        str(second_id): expected,
        str(other_id): signed(other_key),
    }
    # Each customer signed once per view: two of the list's jobs share theirs.
    signs = [(key, TTL)] if key else []
    assert sorted(storage.gets) == sorted([*signs, *signs, (other_key, TTL)])


# 3. The chat: the other side's photo on their messages


@pytest.mark.parametrize("has_photos", [True, False], ids=["photos", "no_photos"])
async def test_job_messages_sender_photo_url(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    storage: FakeStorage,
    has_photos: bool,
) -> None:
    job = await make_job(db_session, world)
    job_id = job.id
    pro_key = customer_key = None
    if has_photos:
        pro_key = await profile_photo(db_session, world.pro)
        customer_key = await account_photo(db_session, world.customer)
    await seed(db_session, job_id, world.customer, T0)
    await seed(db_session, job_id, world.pro, T0 + timedelta(minutes=1))

    as_customer = await db_client.get(messages(job_id), headers=world.customer.headers)
    as_pro = await db_client.get(messages(job_id), headers=world.pro.headers)
    sent = await db_client.post(messages(job_id), json={"body": "hi"}, headers=world.pro.headers)

    assert as_customer.status_code == as_pro.status_code == 200
    # Newest first: the pro's message, then the customer's.
    assert [(m["sender"], m["sender_photo_url"]) for m in as_customer.json()["items"]] == [
        ("pro", signed(pro_key) if pro_key else None),
        ("me", None),
    ]
    assert [(m["sender"], m["sender_photo_url"]) for m in as_pro.json()["items"]] == [
        ("me", None),
        ("customer", signed(customer_key) if customer_key else None),
    ]
    # The sender's own message carries none, as in the thread.
    assert sent.status_code == 201, sent.text
    assert sent.json()["sender_photo_url"] is None
    assert storage.gets == ([(pro_key, TTL), (customer_key, TTL)] if has_photos else [])


# 4. Nobody else: the same 404, nothing signed


@pytest.mark.parametrize(
    ("route", "stranger"),
    [
        ("customer_job", "other_customer"),
        ("pro_job", "other_pro"),
        ("messages", "other_customer"),
        ("messages", "other_pro"),
    ],
)
async def test_non_party_gets_404(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    storage: FakeStorage,
    route: str,
    stranger: str,
) -> None:
    job = await make_job(db_session, world)
    await profile_photo(db_session, world.pro)
    await account_photo(db_session, world.customer)
    await seed(db_session, job.id, world.pro, T0)
    path = {
        "customer_job": customer_job(job.request_id),
        "pro_job": pro_job(job.id),
        "messages": messages(job.id),
    }[route]

    response = await db_client.get(path, headers=getattr(world, stranger).headers)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert storage.gets == []


# 5. A deleted account shows no photo


async def test_deleted_pro_photo_url_null(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, storage: FakeStorage
) -> None:
    job = await make_job(db_session, world)
    job_id, request_id = job.id, job.request_id
    await profile_photo(db_session, world.pro)
    await seed(db_session, job_id, world.pro, T0)
    await delete_account(db_session, world.pro)

    viewed = await db_client.get(customer_job(request_id), headers=world.customer.headers)
    chat = await db_client.get(messages(job_id), headers=world.customer.headers)

    assert viewed.status_code == 200, viewed.text
    pro = viewed.json()["pro"]
    assert (pro["pro_deleted"], pro["photo_url"]) == (True, None)
    assert chat.status_code == 200, chat.text
    assert [(m["sender"], m["sender_photo_url"]) for m in chat.json()["items"]] == [("pro", None)]
    assert storage.gets == []


async def test_deleted_customer_photo_url_null(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, storage: FakeStorage
) -> None:
    job = await make_job(db_session, world)
    job_id = job.id
    await account_photo(db_session, world.customer)
    await seed(db_session, job_id, world.customer, T0)
    await delete_account(db_session, world.customer)

    viewed = await db_client.get(pro_job(job_id), headers=world.pro.headers)
    chat = await db_client.get(messages(job_id), headers=world.pro.headers)

    assert viewed.status_code == 200, viewed.text
    body = viewed.json()
    assert (body["customer_deleted"], body["customer_photo_url"]) == (True, None)
    assert chat.status_code == 200, chat.text
    assert [(m["sender"], m["sender_photo_url"]) for m in chat.json()["items"]] == [
        ("customer", None)
    ]
    assert storage.gets == []


# 6. Before payment: the quotes and the public profile keep the photo null (#53)


async def test_photo_url_stays_null_before_payment(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, storage: FakeStorage
) -> None:
    # The quote accepted, its payment not made: no job yet.
    request, quote = await make_accepted_request(db_session, world, world.pro)
    request_id, quote_id = request.id, quote.id
    await profile_photo(db_session, world.pro)

    listed = await db_client.get(
        f"/v1/requests/{request_id}/quotes", headers=world.customer.headers
    )
    profile = await db_client.get(
        f"/v1/requests/{request_id}/quotes/{quote_id}/pro", headers=world.customer.headers
    )

    assert listed.status_code == 200, listed.text
    assert [item["pro"]["photo_url"] for item in listed.json()["items"]] == [None]
    assert profile.status_code == 200, profile.text
    assert profile.json()["photo_url"] is None
    assert storage.gets == []


# 7. A photo the storage cannot sign is left out, never a failed answer (#655 round 1, B1): the
# job views are also the answers of actions that have already committed.


@pytest.fixture
def lazy_storage(app: FastAPI) -> None:
    """The real lazy provider with the test's broken settings (BROKEN_STORAGE): get_storage
    raises at the first photo to sign, before any network call."""
    app.state.storage = None


def unsigned(caplog: pytest.LogCaptureFixture, *keys: str) -> list[str]:
    """The error types of the party_photo_unsigned records, each an ERROR naming no key."""
    records = [record for record in caplog.records if record.getMessage() == "party_photo_unsigned"]
    for record in records:
        assert record.levelno == logging.ERROR
        for key in keys:
            assert key not in str(vars(record))
    return [vars(record)["error"] for record in records]


@broken_storage
@pytest.mark.usefixtures("lazy_storage")
async def test_start_with_an_unsignable_photo_answers_200_and_stays_committed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY, checked_in_at=datetime.now(UTC))
    job_id = job.id
    key = await account_photo(db_session, world.customer)
    await db_session.commit()  # the setup, released into the fixture's outer transaction

    with caplog.at_level(logging.ERROR):
        response = await db_client.post(
            f"/v1/pros/me/jobs/{job_id}/start", headers=world.pro.headers
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["customer_photo_url"]) == ("in_progress", None)
    await db_session.rollback()  # what the action committed, nothing it left pending
    assert (await job_row(db_session, job_id)).status is JobStatus.IN_PROGRESS
    assert unsigned(caplog, key) == [failure(settings)]


@broken_storage
@pytest.mark.usefixtures("lazy_storage")
async def test_confirm_with_an_unsignable_photo_answers_200_and_stays_committed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    job = await make_job(db_session, world, JobStatus.COMPLETED, completed_at=datetime.now(UTC))
    job_id, request_id = job.id, job.request_id
    key = await profile_photo(db_session, world.pro)
    await db_session.commit()

    with caplog.at_level(logging.ERROR):
        response = await db_client.post(
            f"/v1/requests/{request_id}/job/confirm", headers=world.customer.headers
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["pro"]["photo_url"]) == ("confirmed", None)
    await db_session.rollback()
    assert (await job_row(db_session, job_id)).status is JobStatus.CONFIRMED
    assert unsigned(caplog, key) == [failure(settings)]


@broken_storage
@pytest.mark.usefixtures("lazy_storage")
async def test_reads_leave_an_unsignable_photo_out(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    job = await make_job(db_session, world)
    job_id, request_id = job.id, job.request_id
    pro_key = await profile_photo(db_session, world.pro)
    customer_key = await account_photo(db_session, world.customer)
    await seed(db_session, job_id, world.pro, T0)

    with caplog.at_level(logging.ERROR):
        as_customer = await db_client.get(customer_job(request_id), headers=world.customer.headers)
        as_pro = await db_client.get(pro_job(job_id), headers=world.pro.headers)
        chat = await db_client.get(messages(job_id), headers=world.customer.headers)

    assert as_customer.status_code == as_pro.status_code == chat.status_code == 200
    assert as_customer.json()["pro"]["photo_url"] is None
    assert as_pro.json()["customer_photo_url"] is None
    assert [(m["sender"], m["sender_photo_url"]) for m in chat.json()["items"]] == [("pro", None)]
    assert unsigned(caplog, pro_key, customer_key) == [failure(settings)] * 3


@dataclass
class RefusingStorage(FakeStorage):
    """Signs nothing: presign_get raises `error`."""

    error: Exception = field(default_factory=NoCredentialsError)

    def presign_get(self, key: str, expires_in: int) -> str:
        raise self.error


def test_botocore_refusing_to_sign_leaves_the_photo_out(caplog: pytest.LogCaptureFixture) -> None:
    key = safe_key_for(uuid.uuid4(), ".jpg")
    signer = PartyPhotoSigner(lambda: cast(Storage, RefusingStorage()), TTL)

    with caplog.at_level(logging.ERROR):
        assert signer.url(key) is None

    assert unsigned(caplog, key) == ["NoCredentialsError"]


def test_any_other_error_still_raises() -> None:
    """Only the storage's own failures make an absent photo: a bug is never hidden as one."""
    signer = PartyPhotoSigner(lambda: cast(Storage, RefusingStorage(error=KeyError("probe"))), TTL)

    with pytest.raises(KeyError):
        signer.url(safe_key_for(uuid.uuid4(), ".jpg"))


# 8. The URL names no account (#655, Cesar 2026-12-04): only the photo's privacy-safe copy is
# signed, under an opaque key, and only once it is ready.


def names_an_account(url: str, *parties: Party) -> bool:
    return any(str(party.id) in url or party.id.hex in url for party in parties)


async def test_the_url_the_other_party_receives_names_no_user_id(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, storage: FakeStorage
) -> None:
    job = await make_job(db_session, world)
    job_id, request_id = job.id, job.request_id
    pro_key = await profile_photo(db_session, world.pro)
    customer_key = await account_photo(db_session, world.customer)
    await seed(db_session, job_id, world.customer, T0)
    await seed(db_session, job_id, world.pro, T0 + timedelta(minutes=1))

    card = await db_client.get(customer_job(request_id), headers=world.customer.headers)
    pro_view = await db_client.get(pro_job(job_id), headers=world.pro.headers)
    to_customer = await db_client.get(messages(job_id), headers=world.customer.headers)
    to_pro = await db_client.get(messages(job_id), headers=world.pro.headers)

    urls = [
        card.json()["pro"]["photo_url"],
        to_customer.json()["items"][0]["sender_photo_url"],
        pro_view.json()["customer_photo_url"],
        to_pro.json()["items"][1]["sender_photo_url"],
    ]
    assert urls == [signed(pro_key)] * 2 + [signed(customer_key)] * 2
    for url in urls:
        assert not names_an_account(url, world.customer, world.pro), url
    # Only safe copies were signed, never an original (u/<user_id>/...).
    assert {key for key, _ in storage.gets} == {pro_key, customer_key}
    assert all(key.startswith("m/") for key, _ in storage.gets)


@pytest.mark.parametrize(
    "copy",
    [None, MediaSafeStatus.PENDING, MediaSafeStatus.FAILED],
    ids=["no_copy_yet", "copy_pending", "copy_failed"],
)
async def test_a_photo_without_a_ready_copy_is_null(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    storage: FakeStorage,
    copy: MediaSafeStatus | None,
) -> None:
    job = await make_job(db_session, world)
    job_id, request_id = job.id, job.request_id
    await profile_photo(db_session, world.pro, copy)
    await account_photo(db_session, world.customer, copy)
    await seed(db_session, job_id, world.pro, T0)

    card = await db_client.get(customer_job(request_id), headers=world.customer.headers)
    pro_view = await db_client.get(pro_job(job_id), headers=world.pro.headers)
    chat = await db_client.get(messages(job_id), headers=world.customer.headers)

    assert card.json()["pro"]["photo_url"] is None
    assert pro_view.json()["customer_photo_url"] is None
    assert [m["sender_photo_url"] for m in chat.json()["items"]] == [None]
    assert storage.gets == []


def test_the_signer_never_signs_an_original(caplog: pytest.LogCaptureFixture) -> None:
    storage = FakeStorage()
    signer = PartyPhotoSigner(lambda: cast(Storage, storage), TTL)
    owner = uuid.uuid4()
    key = f"u/{owner}/profile_photo/{uuid.uuid4().hex}.jpg"

    with caplog.at_level(logging.ERROR):
        assert signer.url(key) is None

    assert storage.gets == []
    [refused] = [r for r in caplog.records if r.getMessage() == "party_photo_key_refused"]
    assert refused.levelno == logging.ERROR
    assert str(owner) not in str(vars(refused))


def test_openapi_documents_the_photo_fields(app: FastAPI) -> None:
    schemas = app.openapi()["components"]["schemas"]
    for schema, name in (
        ("QuotePro", "photo_url"),
        ("ProJob", "customer_photo_url"),
        ("ChatMessageOut", "sender_photo_url"),
    ):
        prop = schemas[schema]["properties"][name]
        # Nullable and optional: clients built before these fields keep compiling.
        assert prop["anyOf"] == [{"type": "string"}, {"type": "null"}], schema
        assert name not in schemas[schema].get("required", []), schema
        assert "DOWNLOAD_URL_TTL_SECONDS" in prop["description"], schema
        assert "privacy-safe copy" in prop["description"], schema
