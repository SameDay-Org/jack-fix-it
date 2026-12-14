"""A pro's verification documents over HTTP: POST and GET /v1/pros/me/documents (#37)."""

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.storage import get_storage
from app.modules.categories.models import Category
from app.modules.pros.models import ProDocument, ProDocumentStatus, ProDocumentType, ProProfile
from app.modules.users.types import UserRole
from app.observability import JsonFormatter
from tests.conftest import Committed, make_settings
from tests.test_auth_api import register
from tests.test_pros_profile_api import Caller, FakeStorage, make_caller, make_categories, patch_me
from tests.test_pros_profile_api import queue as queue

URL_TTL = 90  # not the default (300), so the tests prove it comes from the setting
INVALID_MEDIA = {"error": {"code": "invalid_media", "message": "The attached media is invalid."}}
VALIDATION_ERROR = {"error": {"code": "validation_error", "message": "The request is invalid."}}


@pytest.fixture
def settings() -> Settings:
    return make_settings(download_url_ttl_seconds=URL_TTL)


@pytest.fixture
def storage(app: FastAPI) -> FakeStorage:
    fake = FakeStorage()
    app.dependency_overrides[get_storage] = lambda: fake
    return fake


def doc_key(caller: Caller, purpose: str = "pro_document", extension: str = ".pdf") -> str:
    return f"u/{caller.id}/{purpose}/{uuid.uuid4().hex}{extension}"


async def submit(
    client: httpx.AsyncClient, caller: Caller, doc_type: str, key: str | None = None, **extra: Any
) -> httpx.Response:
    body = {"doc_type": doc_type, "file_key": key or doc_key(caller), **extra}
    return await client.post("/v1/pros/me/documents", json=body, headers=caller.headers)


async def listing(client: httpx.AsyncClient, caller: Caller) -> dict[str, Any]:
    response = await client.get("/v1/pros/me/documents", headers=caller.headers)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


async def test_upload_id_and_background_check_then_missing_types_empty(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    before = await listing(db_client, pro)

    id_doc = await submit(db_client, pro, "id", expires_on="2030-01-31")
    check = await submit(db_client, pro, "background_check")
    after = await listing(db_client, pro)

    assert before == {
        "documents": [],
        "history": [],
        "required_types": ["id", "background_check"],
        "missing_types": ["id", "background_check"],
    }
    assert id_doc.status_code == check.status_code == 201
    body = id_doc.json()
    assert (body["doc_type"], body["status"], body["expires_on"]) == ("id", "pending", "2030-01-31")
    assert body["rejection_reason"] is None
    checked = check.json()
    assert (checked["doc_type"], checked["status"], checked["expires_on"]) == (
        "background_check",
        "pending",
        None,
    )
    assert after["missing_types"] == []
    assert {d["doc_type"] for d in after["documents"]} == {"id", "background_check"}


async def test_license_required_only_when_a_category_requires_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    plain, licensed = await make_categories(db_session, "test-plain", "test-licensed")
    await db_session.execute(
        update(Category).where(Category.id == licensed.id).values(requires_license=True)
    )
    await patch_me(db_client, pro, category_ids=[str(plain.id)])
    without = await listing(db_client, pro)

    await patch_me(db_client, pro, category_ids=[str(plain.id), str(licensed.id)])
    with_license = await listing(db_client, pro)
    await submit(db_client, pro, "license")
    after_license = await listing(db_client, pro)

    assert without["required_types"] == ["id", "background_check"]
    assert with_license["required_types"] == ["id", "license", "background_check"]
    assert with_license["missing_types"] == ["id", "license", "background_check"]
    assert after_license["missing_types"] == ["id", "background_check"]


async def test_resubmission_supersedes_pending_same_type(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    first = (await submit(db_client, pro, "id")).json()
    other_type = (await submit(db_client, pro, "background_check")).json()

    second = (await submit(db_client, pro, "id")).json()

    rows = {row.id: row for row in await documents_of(db_session)}
    assert rows[uuid.UUID(first["id"])].status is ProDocumentStatus.SUPERSEDED
    assert rows[uuid.UUID(second["id"])].status is ProDocumentStatus.PENDING
    assert rows[uuid.UUID(other_type["id"])].status is ProDocumentStatus.PENDING
    listed = await listing(db_client, pro)
    assert {d["id"] for d in listed["documents"]} == {second["id"], other_type["id"]}
    assert listed["history"] == []


async def test_approved_history_kept(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    approved = (await submit(db_client, pro, "background_check")).json()
    rejected = (await submit(db_client, pro, "id")).json()
    # The admin review (#41) is not built yet: set the outcomes directly. One test transaction
    # gives every row the same now(), so the older documents get earlier dates.
    for doc_id, status, reason, day in (
        (approved["id"], "approved", None, 1),
        (rejected["id"], "rejected", "Blurry photo", 2),
    ):
        await db_session.execute(
            update(ProDocument)
            .where(ProDocument.id == uuid.UUID(doc_id))
            .values(
                status=status,
                rejection_reason=reason,
                created_at=datetime(2026, 1, day, tzinfo=UTC),
            )
        )

    renewed = (await submit(db_client, pro, "background_check")).json()
    listed = await listing(db_client, pro)

    statuses = {row.id: row.status for row in await documents_of(db_session)}
    assert statuses[uuid.UUID(approved["id"])] is ProDocumentStatus.APPROVED
    latest = {d["doc_type"]: d for d in listed["documents"]}
    assert latest["background_check"]["id"] == renewed["id"]
    assert latest["id"]["status"] == "rejected"
    assert latest["id"]["rejection_reason"] == "Blurry photo"
    assert [d["id"] for d in listed["history"]] == [approved["id"]]
    # A rejected ID does not cover its type; the pending background check does.
    assert listed["missing_types"] == ["id"]


@pytest.mark.parametrize(
    "key_for",
    [
        lambda me, other: doc_key(other),
        lambda me, other: doc_key(me, "profile_photo", ".jpg"),
        lambda me, other: doc_key(me, "pro_document", ".mp4"),
        lambda me, other: "../" + doc_key(me),
        lambda me, other: doc_key(me) + "0" * 300,
    ],
    ids=["other_user", "wrong_purpose", "video", "malformed", "overlong"],
)
async def test_other_users_key_or_wrong_purpose_422(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    storage: FakeStorage,
    key_for: Any,
) -> None:
    me = await make_caller(db_session)
    other = await make_caller(db_session)
    key = key_for(me, other)

    response = await submit(db_client, me, "id", key)

    assert response.status_code == 422
    assert response.json() == INVALID_MEDIA
    assert key not in response.text


async def test_reused_key_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    key = doc_key(pro)
    assert (await submit(db_client, pro, "id", key)).status_code == 201

    again = await submit(db_client, pro, "background_check", key)

    assert again.status_code == 422
    assert again.json() == INVALID_MEDIA
    # The failed submission superseded nothing: the ID is still pending.
    [row] = await documents_of(db_session)
    assert row.status is ProDocumentStatus.PENDING


async def test_reused_key_same_type_rolls_back_the_supersede(
    committed: Committed, storage: FakeStorage
) -> None:
    # Real sessions and commits: a retry of the pending ID's type supersedes it before the
    # insert fails on the reused key, so only a rollback of the whole transaction keeps it.
    body = (await register(committed.client, email=committed.email, role="pro")).json()
    pro = Caller(
        id=uuid.UUID(body["user"]["id"]),
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    key = doc_key(pro)
    try:
        first = await submit(committed.client, pro, "id", key)
        assert first.status_code == 201

        again = await submit(committed.client, pro, "id", key)

        assert again.status_code == 422
        assert again.json() == INVALID_MEDIA
        listed = await listing(committed.client, pro)
        assert [(d["id"], d["status"]) for d in listed["documents"]] == [
            (first.json()["id"], "pending")
        ]
        async with committed.sessions() as reader:
            statement = select(ProDocument.status).where(
                ProDocument.id == uuid.UUID(first.json()["id"])
            )
            assert await reader.scalar(statement) is ProDocumentStatus.PENDING
    finally:
        async with committed.sessions() as session:
            profile_ids = select(ProProfile.id).where(ProProfile.user_id == pro.id)
            await session.execute(delete(ProDocument).where(ProDocument.pro_id.in_(profile_ids)))
            await session.execute(delete(ProProfile).where(ProProfile.user_id == pro.id))
            await session.commit()


async def test_past_expiry_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    today = datetime.now(UTC).date()

    past = await submit(
        db_client, pro, "license", expires_on=(today - timedelta(days=1)).isoformat()
    )
    same_day = await submit(db_client, pro, "license", expires_on=today.isoformat())

    assert past.status_code == 422
    assert past.json() == VALIDATION_ERROR
    assert same_day.status_code == 201


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "approved"},
        {"rejection_reason": "n/a"},
        {"reviewed_by": str(uuid.uuid4())},
        {"reviewed_at": "2026-10-22T00:00:00Z"},
        {"pro_id": str(uuid.uuid4())},
    ],
    ids=lambda extra: next(iter(extra)),
)
async def test_forbidden_fields_422(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    storage: FakeStorage,
    extra: dict[str, str],
) -> None:
    pro = await make_caller(db_session)

    response = await submit(db_client, pro, "id", **extra)

    assert response.status_code == 422
    assert response.json() == VALIDATION_ERROR
    assert await documents_of(db_session) == []


async def test_unknown_type_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)

    response = await submit(db_client, pro, "passport")

    assert response.status_code == 422
    assert response.json() == VALIDATION_ERROR


# The background check replaces insurance (Cesar, 2026-12-14)


@pytest.mark.parametrize("extra", [{}, {"expires_on": "2030-01-31"}], ids=["undated", "dated"])
async def test_insurance_is_no_longer_accepted(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    storage: FakeStorage,
    caplog: pytest.LogCaptureFixture,
    extra: dict[str, str],
) -> None:
    """A new insurance submission gets the very answer of a type the API does not know, and
    changes nothing: no new document, and the pro's insurance still pending from before the
    change is not superseded. Nothing of the refused body is logged."""
    pro = await make_caller(db_session)
    assert (await submit(db_client, pro, "id")).status_code == 201
    [id_doc] = await documents_of(db_session)
    pending = ProDocument(
        pro_id=id_doc.pro_id, doc_type=ProDocumentType.INSURANCE, file_key=doc_key(pro)
    )
    db_session.add(pending)
    await db_session.flush()
    unknown = await submit(db_client, pro, "passport")
    key = doc_key(pro)

    with caplog.at_level(logging.DEBUG):
        response = await submit(db_client, pro, "insurance", key, **extra)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert response.content == unknown.content
    rows = {row.id: row.status for row in await documents_of(db_session)}
    assert rows == {id_doc.id: ProDocumentStatus.PENDING, pending.id: ProDocumentStatus.PENDING}
    assert key not in caplog.text


async def test_a_background_check_has_no_expiry_date(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    """An expiry date with a background check is refused (422), not dropped: the pro's app
    must not believe it was kept."""
    pro = await make_caller(db_session)
    future = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()

    dated = await submit(db_client, pro, "background_check", expires_on=future)
    undated = await submit(db_client, pro, "background_check", expires_on=None)

    assert (dated.status_code, dated.json()) == (422, VALIDATION_ERROR)
    assert undated.status_code == 201
    [row] = await documents_of(db_session)
    assert (row.doc_type, row.expires_on) == (ProDocumentType.BACKGROUND_CHECK, None)


async def test_the_background_check_is_missing_until_one_covers_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    """A pro whose insurance was approved before the change still has a background check to
    send: the insurance reads, as the latest of its type, and covers nothing required. A
    pending background check covers its type, as every pending document does; a rejected one
    does not, and an approved one does."""
    pro = await make_caller(db_session)
    first = await submit(db_client, pro, "id")
    profile_id = (await documents_of(db_session))[0].pro_id
    insurance = ProDocument(
        pro_id=profile_id,
        doc_type=ProDocumentType.INSURANCE,
        file_key=doc_key(pro),
        status=ProDocumentStatus.APPROVED,
        expires_on=date(2030, 1, 31),
    )
    db_session.add(insurance)
    await db_session.flush()

    with_insurance = await listing(db_client, pro)
    check = (await submit(db_client, pro, "background_check")).json()
    pending = await listing(db_client, pro)
    await review_as(db_session, check["id"], ProDocumentStatus.REJECTED)
    rejected = await listing(db_client, pro)
    renewed = (await submit(db_client, pro, "background_check")).json()
    await review_as(db_session, renewed["id"], ProDocumentStatus.APPROVED)
    approved = await listing(db_client, pro)

    assert first.status_code == 201
    latest = {d["doc_type"]: d for d in with_insurance["documents"]}
    assert set(latest) == {"id", "insurance"}
    assert (latest["insurance"]["status"], latest["insurance"]["expires_on"]) == (
        "approved",
        "2030-01-31",
    )
    assert with_insurance["required_types"] == ["id", "background_check"]
    assert with_insurance["missing_types"] == ["background_check"]
    assert pending["missing_types"] == []
    assert rejected["missing_types"] == ["background_check"]
    assert approved["missing_types"] == []


async def review_as(session: AsyncSession, document_id: str, status: ProDocumentStatus) -> None:
    """Staff's decision on a document, set directly (the review itself is #41's tests')."""
    reason = "Blurry photo" if status is ProDocumentStatus.REJECTED else None
    await session.execute(
        update(ProDocument)
        .where(ProDocument.id == uuid.UUID(document_id))
        .values(status=status, rejection_reason=reason)
    )


@pytest.mark.parametrize("role", [UserRole.CUSTOMER, UserRole.AGENT, UserRole.ADMIN])
async def test_customer_agent_admin_403(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage, role: UserRole
) -> None:
    caller = await make_caller(db_session, role)

    for response in (
        await submit(db_client, caller, "id"),
        await db_client.get("/v1/pros/me/documents", headers=caller.headers),
    ):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"


@dataclass(frozen=True)
class Documents:
    current: set[str]  # document ids
    history: list[str]
    keys: set[str]


async def documents_with_history(
    client: httpx.AsyncClient, session: AsyncSession, pro: Caller
) -> Documents:
    """A pending ID, plus an approved background check renewed by a pending one: the approved
    one is history. Submitting creates the pro's profile."""
    keys = [doc_key(pro) for _ in range(3)]
    approved = (await submit(client, pro, "background_check", keys[0])).json()
    await session.execute(
        update(ProDocument)
        .where(ProDocument.id == uuid.UUID(approved["id"]))
        .values(status="approved", created_at=datetime(2026, 1, 1, tzinfo=UTC))
    )
    renewed = (await submit(client, pro, "background_check", keys[1])).json()
    id_doc = (await submit(client, pro, "id", keys[2])).json()
    return Documents({renewed["id"], id_doc["id"]}, [approved["id"]], set(keys))


async def test_each_pro_sees_only_their_documents(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    # Both pros have a profile and documents of the same types, so only the owner filter
    # keeps them apart, in `documents` and in `history`.
    ana, bruno = await make_caller(db_session), await make_caller(db_session)
    owned = {
        ana.id: await documents_with_history(db_client, db_session, ana),
        bruno.id: await documents_with_history(db_client, db_session, bruno),
    }

    for pro in (ana, bruno):
        listed = await listing(db_client, pro)
        mine = owned[pro.id]
        assert {d["id"] for d in listed["documents"]} == mine.current
        assert [d["id"] for d in listed["history"]] == mine.history
        assert {d["url"] for d in listed["documents"] + listed["history"]} == {
            f"https://storage.example.invalid/get/{key}?sig=fake" for key in mine.keys
        }
    assert owned[ana.id].keys.isdisjoint(owned[bruno.id].keys)

    # Bruno cannot submit Ana's upload, and her documents stay as they were.
    before = {row.id: row.status for row in await documents_of(db_session)}
    for key in owned[ana.id].keys:
        stolen = await submit(db_client, bruno, "id", key)
        assert stolen.status_code == 422
        assert stolen.json() == INVALID_MEDIA
    assert {row.id: row.status for row in await documents_of(db_session)} == before
    listed = await listing(db_client, ana)
    assert {d["id"] for d in listed["documents"]} == owned[ana.id].current
    assert [d["id"] for d in listed["history"]] == owned[ana.id].history


async def test_presigned_urls_use_settings_ttl(
    db_client: httpx.AsyncClient, db_session: AsyncSession, storage: FakeStorage
) -> None:
    pro = await make_caller(db_session)
    key = doc_key(pro, extension=".png")

    submitted = (await submit(db_client, pro, "id", key)).json()
    [listed] = (await listing(db_client, pro))["documents"]

    for body in (submitted, listed):
        assert body["url"] == f"https://storage.example.invalid/get/{key}?sig=fake"
        delta = datetime.fromisoformat(body["expires_at"]) - datetime.now(UTC)
        assert timedelta(seconds=URL_TTL - 5) < delta <= timedelta(seconds=URL_TTL)
    assert storage.gets == [(key, URL_TTL), (key, URL_TTL)]


async def test_no_pii_in_logs(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    storage: FakeStorage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pro = await make_caller(db_session)
    key = doc_key(pro)

    with caplog.at_level(logging.DEBUG):
        await submit(db_client, pro, "id", key, expires_on="2031-05-17")
        await listing(db_client, pro)

    output = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    for secret in (key, "sig=fake", "2031-05-17"):
        assert secret not in output
    [record] = [r for r in caplog.records if r.message == "pro_document_submitted"]
    payload = json.loads(JsonFormatter().format(record))
    assert set(payload) - {"timestamp", "level", "logger", "message", "request_id"} == {
        "user_id",
        "document_id",
        "doc_type",
        "superseded",
    }


async def documents_of(session: AsyncSession) -> list[ProDocument]:
    statement = select(ProDocument).execution_options(populate_existing=True)
    return list((await session.scalars(statement)).all())
