"""The other party's photo on the job screens and in the chat (Cesar, 2026-12-03, client-pro
fixes item 5): QuotePro.photo_url on the customer's job, ProJob.customer_photo_url on the pro's,
ChatMessageOut.sender_photo_url in the thread. Each is a presigned GET URL of the stored photo,
signed as UserOut.photo and ProProfileOut.photo are: the pro's profile photo, the customer's ID
photo.

Who sees what does not change: only the job's two parties get a URL, and before payment (the
quote list, the pro's public profile) the pro's photo stays null.
"""

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.storage import PresignedUpload
from app.modules.addresses.models import Address
from app.modules.chat.models import JobMessage
from app.modules.pros.models import ProProfile
from app.modules.users.models import User
from app.modules.users.types import UserStatus
from tests.conftest import make_settings
from tests.job_world import JobWorld, Party, Pro, build_world, make_accepted_request, make_job
from tests.job_world import record_pushes as record_job_pushes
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


@pytest.fixture
def settings() -> Settings:
    return make_settings(download_url_ttl_seconds=TTL)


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


def _key(user_id: uuid.UUID) -> str:
    return f"u/{user_id}/profile_photo/{uuid.uuid4().hex}.jpg"


async def profile_photo(session: AsyncSession, pro: Pro) -> str:
    """The pro's public profile photo (ProProfileOut.photo)."""
    key = _key(pro.id)
    await session.execute(
        update(ProProfile).where(ProProfile.id == pro.profile_id).values(photo_key=key)
    )
    return key


async def account_photo(session: AsyncSession, party: Party) -> str:
    """The account's ID photo (UserOut.photo, #250)."""
    key = _key(party.id)
    await session.execute(update(User).where(User.id == party.id).values(photo_key=key))
    return key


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
