"""The panel's home board (#777): GET /v1/admin/home."""

import json
import logging
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import event, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.config import Settings
from app.integrations.storage import get_storage, get_storage_provider
from app.modules.addresses.models import Address
from app.modules.adminhome.repository import HomeRepository
from app.modules.adminhome.router import get_home_clock
from app.modules.adminhome.schemas import HomeCardKey
from app.modules.adminhome.service import AdminHomeService, HomeConfig
from app.modules.adminhome.targets import HomeTargets
from app.modules.audit.models import AuditLog
from app.modules.audit.types import AuditAction, AuditEntityType
from app.modules.auth.models import RefreshToken
from app.modules.categories.models import Category
from app.modules.categories.repository import CategoryRepository
from app.modules.disputes.models import Dispute, DisputeReason, DisputeResolution, DisputeStatus
from app.modules.disputes.repository import DisputeRepository
from app.modules.jobs.models import JobStatus
from app.modules.ops.models import RequestFollowup
from app.modules.ops.repository import FollowupRepository
from app.modules.ops.router import get_ops_clock
from app.modules.pros.models import (
    ProCategory,
    ProDocument,
    ProDocumentStatus,
    ProDocumentType,
    ProProfile,
    ProVerificationStatus,
)
from app.modules.pros.repository import ProDocumentRepository, ProProfileRepository
from app.modules.requests.models import RequestOrigin, RequestStatus, ServiceRequest
from app.modules.requests.queue_repository import RequestQueueRepository
from app.modules.service_areas.models import ServiceArea
from app.modules.service_areas.repository import ServiceAreaRepository
from app.modules.staff.repository import StaffPermissionRepository
from app.modules.staff.types import ALL_PERMISSIONS, Permission
from app.modules.support.models import SupportTicket, TicketRole, TicketStatus, TicketTopic
from app.modules.support.repository import SupportTicketRepository
from app.modules.users.models import User
from app.modules.users.repository import UserRepository
from app.modules.users.types import UserAccount, UserRole, UserStatus
from tests.conftest import make_settings
from tests.helpers import as_status_writer, letter_tag
from tests.job_world import (
    CUSTOMER_EMAIL,
    CUSTOMER_FIRST,
    CUSTOMER_LAST,
    CUSTOMER_PHONE,
    DESCRIPTION,
    LINE1,
    LINE2,
    PRO_EMAIL,
    PRO_PHONE,
    JobWorld,
    Party,
    _user,
    build_world,
    headers_for,
    make_job,
)
from tests.staff_helpers import grant, revoke_all
from tests.test_pros_profile_api import FakeStorage

PATH: Final = "/v1/admin/home"
ZONE: Final = "America/New_York"
# 2031-04-20 08:00 in New York.
NOW: Final = datetime(2031, 4, 20, 12, 0, tzinfo=UTC)
# Not the defaults (15 minutes, 24, 24 and 48 hours): the tests prove the settings are read.
QUEUE_MINUTES: Final = 7
DISPUTE_HOURS: Final = 5
TICKET_HOURS: Final = 6
PRO_HOURS: Final = 9
TARGETS: Final = {
    "requests_waiting": timedelta(minutes=QUEUE_MINUTES),
    "disputes_open": timedelta(hours=DISPUTE_HOURS),
    "support_open": timedelta(hours=TICKET_HOURS),
    "pros_pending": timedelta(hours=PRO_HOURS),
}
KEYS: Final = [
    "requests_waiting",
    "requests_stalled",
    "requests_unattended",
    "followups_due",
    "pros_pending",
    "documents_review",
    "disputes_open",
    "support_open",
    "chats_waiting",
]
NOT_YET: Final = {"requests_stalled", "chats_waiting"}
# Only an admin's: whatever an agent holds, they never see it.
UNATTENDED: Final = "requests_unattended"
AGENT_KEYS: Final = [key for key in KEYS if key != UNATTENDED]
# The address's ZIP is served as CITY; its customer typed TYPED_CITY.
ZIP: Final = "32899"
CITY: Final = "Orlando"
TYPED_CITY: Final = "Typedville"
PENDING_LAST: Final = "Pendinglast"
PENDING_PHONE: Final = "+13055550177"
TICKET_TEXT: Final = "zq777 the pro never came, call me on 305 555 0188"
VISITOR_NAME: Final = "Visitor Zqname"
VISITOR_EMAIL: Final = "visitor-zq777@leak.example"
DISPUTE_TEXT: Final = "zq777 the sink still leaks"
NOTE_TEXT: Final = "zq777 call her back after lunch"
BIO_TEXT: Final = "zq777 twenty years fixing pipes"
LEAKS: Final = (
    CUSTOMER_EMAIL,
    CUSTOMER_PHONE,
    CUSTOMER_FIRST,
    CUSTOMER_LAST,
    PRO_EMAIL,
    PRO_PHONE,
    "Pérez",
    LINE1,
    LINE2,
    TYPED_CITY,
    DESCRIPTION,
    PENDING_LAST,
    PENDING_PHONE,
    "leak.example",
    VISITOR_NAME,
    "zq777",
    "305 555 0188",
)
FORBIDDEN: Final = {
    "error": {"code": "forbidden", "message": "You do not have access to this resource."}
}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        business_time_zone=ZONE,
        home_queue_target_minutes=QUEUE_MINUTES,
        home_dispute_target_hours=DISPUTE_HOURS,
        home_ticket_target_hours=TICKET_HOURS,
        home_pro_pending_target_hours=PRO_HOURS,
        request_list_default_limit=50,
    )


@pytest.fixture
def clock(app: FastAPI) -> Clock:
    """One clock for the board and for the follow-ups list it is compared with."""
    fixed = Clock()
    app.dependency_overrides[get_home_clock] = lambda: fixed
    app.dependency_overrides[get_ops_clock] = lambda: fixed
    return fixed


@pytest.fixture
async def world(app: FastAPI, db_session: AsyncSession, clock: Clock) -> JobWorld:
    # Committed, here and after every seed below: the board ends its transaction with a
    # rollback.
    # The lists the board is compared with sign files: the queue's and the pros'.
    app.dependency_overrides[get_storage_provider] = lambda: lambda: FakeStorage()
    app.dependency_overrides[get_storage] = lambda: FakeStorage()
    built = await build_world(db_session)
    db_session.add(ServiceArea(region="Test", city=CITY, state="FL", zip_code=ZIP))
    await db_session.execute(
        update(Address)
        .where(Address.id == built.address_id)
        .values(city=TYPED_CITY, zip_code=f"{ZIP}-1234")
    )
    await db_session.commit()
    return built


# --- Seeds ---


async def kept[RowT](session: AsyncSession, row: RowT) -> RowT:
    """`row` inserted, read back and detached. The board ends its transactions with a
    rollback, which expires every row the session still holds, and an expired row cannot
    be read outside a database call: a detached one keeps what it read."""
    session.add(row)
    await session.flush()
    await session.refresh(row)
    session.expunge(row)
    return row


def _at(created_at: datetime | None) -> dict[str, datetime]:
    return {} if created_at is None else {"created_at": created_at}


async def add_request(
    session: AsyncSession,
    world: JobWorld,
    status: RequestStatus = RequestStatus.RECEIVED,
    *,
    created_at: datetime | None = None,
    **fields: Any,
) -> ServiceRequest:
    values: dict[str, Any] = {
        "customer_id": world.customer.id,
        "address_id": world.address_id,
        "category_id": world.category_id,
        "description": f"{DESCRIPTION}, call {CUSTOMER_PHONE}",
        "origin": RequestOrigin.APP,
        **_at(created_at),
        **fields,
    }
    request = ServiceRequest(status=status, **values)
    async with as_status_writer(session):  # the database guard (#163)
        session.add(request)
        await session.flush()
    return await kept(session, request)


async def add_dispute(
    session: AsyncSession,
    world: JobWorld,
    *,
    created_at: datetime | None = None,
    resolved: bool = False,
) -> Dispute:
    job = await make_job(session, world, JobStatus.COMPLETED)
    closed: dict[str, Any] = {}
    if resolved:
        closed = {
            "status": DisputeStatus.RESOLVED,
            "resolution": DisputeResolution.RELEASED,
            "resolved_by": world.admin.id,
            "resolved_at": NOW,
            "resolution_note": "zq777 note",
            "pro_release_cents": 0,
            "customer_refund_cents": 0,
        }
    dispute = Dispute(
        job_id=job.id,
        opened_by=world.customer.id,
        reason_code=DisputeReason.POOR_QUALITY,
        description=DISPUTE_TEXT,
        **_at(created_at),
        **closed,
    )
    return await kept(session, dispute)


async def add_pro(
    session: AsyncSession,
    first_name: str,
    *,
    status: ProVerificationStatus = ProVerificationStatus.PENDING,
    created_at: datetime | None = None,
    category_ids: Sequence[uuid.UUID] = (),
    deleted: bool = False,
    phone: str | None = None,
) -> ProProfile:
    user = User(
        password_hash="x",
        role=UserRole.PRO,
        email=f"pending-{uuid.uuid4().hex[:8]}@leak.example",
        phone=phone,
        first_name=first_name,
        last_name=PENDING_LAST,
        **({"status": UserStatus.DELETED, "deleted_at": NOW} if deleted else {}),
    )
    session.add(user)
    await session.flush()
    profile = ProProfile(
        user_id=user.id, verification_status=status, bio=BIO_TEXT, **_at(created_at)
    )
    profile = await kept(session, profile)
    session.add_all(
        ProCategory(pro_id=profile.id, category_id=category_id) for category_id in category_ids
    )
    await session.flush()
    return profile


async def add_document(
    session: AsyncSession,
    profile: ProProfile,
    doc_type: ProDocumentType,
    *,
    status: ProDocumentStatus = ProDocumentStatus.PENDING,
    created_at: datetime | None = None,
) -> ProDocument:
    document = ProDocument(
        pro_id=profile.id,
        doc_type=doc_type,
        file_key=f"pro-documents/{uuid.uuid4().hex}.pdf",
        status=status,
        **_at(created_at),
    )
    return await kept(session, document)


async def add_ticket(
    session: AsyncSession,
    world: JobWorld,
    topic: TicketTopic = TicketTopic.PAYMENT,
    *,
    status: TicketStatus = TicketStatus.OPEN,
    created_at: datetime | None = None,
    visitor: bool = False,
) -> SupportTicket:
    writer: dict[str, Any] = (
        {"role": TicketRole.VISITOR, "contact_name": VISITOR_NAME, "contact_email": VISITOR_EMAIL}
        if visitor
        else {"user_id": world.customer.id, "role": TicketRole.CUSTOMER}
    )
    ticket = SupportTicket(
        topic=topic,
        message=TICKET_TEXT,
        status=status,
        closed_at=NOW if status == TicketStatus.CLOSED else None,
        **writer,
        **_at(created_at),
    )
    return await kept(session, ticket)


async def add_followup(
    session: AsyncSession,
    request: ServiceRequest,
    assigned_to: uuid.UUID,
    due_at: datetime,
    *,
    done: bool = False,
) -> RequestFollowup:
    followup = RequestFollowup(
        request_id=request.id,
        assigned_to=assigned_to,
        created_by=assigned_to,
        due_at=due_at,
        note=NOTE_TEXT,
        **({"done_at": NOW, "done_by": assigned_to} if done else {}),
    )
    return await kept(session, followup)


async def add_audit(
    session: AsyncSession,
    actor: Party,
    action: AuditAction,
    after: dict[str, str | None],
    created_at: datetime,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor.id,
            action=action.value,
            entity_type=AuditEntityType.SERVICE_REQUEST.value,
            entity_id=uuid.uuid4(),
            before={},
            after=after,
            reason=None,
            created_at=created_at,
        )
    )
    await session.flush()


async def read(client: httpx.AsyncClient, staff: Party) -> dict[str, Any]:
    response = await client.get(PATH, headers=staff.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def cards(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {card["key"]: card for card in body["cards"]}


def ids(card: dict[str, Any]) -> list[str]:
    return [item["id"] for item in card["items"]]


async def listed(client: httpx.AsyncClient, staff: Party, path: str, **params: str) -> Any:
    response = await client.get(path, params=params, headers=staff.headers)
    assert response.status_code == 200, response.text
    return response.json()


# --- Access ---


async def test_home_requires_staff(db_client: httpx.AsyncClient, world: JobWorld) -> None:
    anonymous = await db_client.get(PATH)
    customer = await db_client.get(PATH, headers=world.customer.headers)
    pro = await db_client.get(PATH, headers=world.pro.headers)
    agent = await db_client.get(PATH, headers=world.agent.headers)
    admin = await db_client.get(PATH, headers=world.admin.headers)

    assert anonymous.status_code == 401
    assert (customer.status_code, customer.json()) == (403, FORBIDDEN)
    assert (pro.status_code, pro.json()) == (403, FORBIDDEN)
    assert (agent.status_code, admin.status_code) == (200, 200)
    for response in (anonymous, customer, pro, agent, admin):
        assert response.headers["cache-control"] == "no-store"


async def test_followups_are_the_readers_own_and_due_by_the_end_of_today(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Midnight in New York on the 21st is 04:00 UTC. Another staff member's follow-up never
    shows, not even to an admin: the card is the reader's own."""
    request = await add_request(db_session, world, RequestStatus.FINDING_PRO)
    midnight = datetime(2031, 4, 21, 4, 0, tzinfo=UTC)
    overdue = await add_followup(db_session, request, world.agent.id, NOW - timedelta(days=3))
    later_today = await add_followup(db_session, request, world.agent.id, NOW + timedelta(hours=9))
    last = await add_followup(db_session, request, world.agent.id, midnight - timedelta(seconds=1))
    await add_followup(db_session, request, world.agent.id, midnight)  # tomorrow
    await add_followup(db_session, request, world.agent.id, NOW - timedelta(hours=1), done=True)
    admins = await add_followup(db_session, request, world.admin.id, NOW - timedelta(hours=2))
    await db_session.commit()

    agent = await read(db_client, world.agent)
    admin = await read(db_client, world.admin)

    card = cards(agent)["followups_due"]
    assert (card["count"], card["target_seconds"]) == (3, None)
    # The most overdue first; each opens its request and carries when it is due.
    assert ids(card) == [str(overdue.id), str(later_today.id), str(last.id)]
    assert card["oldest_at"] == card["items"][0]["due_at"] == "2031-04-17T12:00:00Z"
    assert card["newest_at"] == "2031-04-21T03:59:59Z"
    for item in card["items"]:
        assert item["href_path"] == f"/admin/requests/{request.id}"
        assert item["badge"] is None
        assert item["label"] == {
            "category": None,
            "city": None,
            "request_code": request.public_code,
            "topic": None,
            "first_name": None,
            "document_type": None,
        }
    assert agent["me"]["followups_due"] == 3
    # The same rows as the follow-ups list and its badge.
    summary = await listed(db_client, world.agent, "/v1/admin/followups/summary")
    page = await listed(db_client, world.agent, "/v1/admin/followups")
    assert summary == {"due_today": 3}
    assert [item["id"] for item in page["items"]] == ids(card)
    assert ids(cards(admin)["followups_due"]) == [str(admins.id)]
    assert admin["me"]["followups_due"] == 1


# --- Counts ---


async def seed_board(session: AsyncSession, world: JobWorld) -> dict[str, Any]:
    """What the issue names: 3 waiting requests and 1 held, 2 open disputes, 2 pending pros
    and 1 deleted, 4 tickets; plus the rows that must not count."""
    base = NOW - timedelta(hours=2)
    waiting = [
        await add_request(session, world, created_at=base + timedelta(minutes=1)),
        await add_request(session, world, RequestStatus.REVIEWING, created_at=base),
        # A guest's web request waits like any other.
        await add_request(
            session,
            world,
            created_at=base + timedelta(minutes=2),
            origin=RequestOrigin.WEB,
            category_id=None,
        ),
    ]
    held = await add_request(
        session, world, RequestStatus.REVIEWING, created_at=base, info_requested_at=NOW
    )
    claimed = await add_request(session, world, assigned_agent_id=world.agent.id)
    await add_request(session, world, RequestStatus.FINDING_PRO)
    await add_request(session, world, RequestStatus.CANCELLED)
    disputes = [
        await add_dispute(session, world, created_at=base),
        await add_dispute(session, world, created_at=base + timedelta(minutes=5)),
    ]
    await add_dispute(session, world, resolved=True)
    other = await kept(
        session,
        Category(slug=f"a-{letter_tag()}", names={"en": "Electrical", "es": "Electricidad"}),
    )
    pros = [
        await add_pro(
            session,
            "Lena",
            created_at=base,
            category_ids=(world.category_id, other.id),
            phone=PENDING_PHONE,
        ),
        await add_pro(session, "Omar", created_at=base + timedelta(minutes=5)),
    ]
    gone = await add_pro(session, "Gone", deleted=True)
    await add_pro(session, "Rejected", status=ProVerificationStatus.REJECTED)
    documents = [
        await add_document(session, pros[0], ProDocumentType.ID, created_at=base),
        await add_document(
            session, pros[0], ProDocumentType.INSURANCE, created_at=base + timedelta(minutes=5)
        ),
    ]
    await add_document(session, pros[1], ProDocumentType.ID, status=ProDocumentStatus.APPROVED)
    await add_document(
        session, pros[1], ProDocumentType.LICENSE, status=ProDocumentStatus.SUPERSEDED
    )
    tickets = [
        await add_ticket(session, world, TicketTopic.PAYMENT, created_at=base),
        await add_ticket(
            session,
            world,
            TicketTopic.SAFETY,
            status=TicketStatus.IN_PROGRESS,
            created_at=base + timedelta(minutes=5),
        ),
        await add_ticket(
            session, world, TicketTopic.ACCOUNT, created_at=base + timedelta(minutes=10)
        ),
        await add_ticket(
            session,
            world,
            TicketTopic.OTHER,
            created_at=base + timedelta(minutes=15),
            visitor=True,
        ),
    ]
    await add_ticket(session, world, status=TicketStatus.CLOSED)
    followup = await add_followup(session, claimed, world.agent.id, NOW - timedelta(hours=1))
    await session.commit()
    return {
        "waiting": waiting,
        "held": held,
        "claimed": claimed,
        "disputes": disputes,
        "pros": pros,
        "gone": gone,
        "other_category": other,
        "documents": documents,
        "tickets": tickets,
        "followup": followup,
    }


async def test_home_counts_match_each_area_list(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    seeded = await seed_board(db_session, world)
    staff = world.agent

    home = cards(await read(db_client, staff))

    # Requests: the queue's list of what nobody holds, in the two statuses, less the one on
    # hold for the customer (the list has no filter for it).
    unclaimed: set[str] = set()
    for status in ("received", "reviewing"):
        page = await listed(
            db_client, staff, "/v1/admin/requests", assigned="unassigned", status=status
        )
        unclaimed |= {item["id"] for item in page["items"]}
    held = str(seeded["held"].id)
    assert held in unclaimed
    assert home["requests_waiting"]["count"] == len(unclaimed - {held}) == 3
    assert set(ids(home["requests_waiting"])) == unclaimed - {held}
    # Disputes.
    disputes = await listed(db_client, staff, "/v1/admin/disputes", status="open")
    assert home["disputes_open"]["count"] == len(disputes["disputes"]) == 2
    assert ids(home["disputes_open"]) == [item["id"] for item in disputes["disputes"]]
    # Pros: the Pending list leaves the deleted account out (#607), and so does the board.
    pros = await listed(db_client, staff, "/v1/admin/pros", status="pending")
    assert home["pros_pending"]["count"] == pros["counts"]["pending"] == len(pros["items"]) == 2
    assert ids(home["pros_pending"]) == [item["id"] for item in pros["items"]]
    assert str(seeded["gone"].id) not in ids(home["pros_pending"])
    # Documents: what the Pending pros' rows count as pending.
    assert home["documents_review"]["count"] == 2
    assert sum(item["documents"]["pending"] for item in pros["items"]) == 2
    # Tickets: open and in progress.
    tickets = [
        item
        for status in ("open", "in_progress")
        for item in (await listed(db_client, staff, "/v1/admin/support/tickets", status=status))[
            "items"
        ]
    ]
    assert home["support_open"]["count"] == len(tickets) == 4
    assert set(ids(home["support_open"])) == {item["id"] for item in tickets}
    # Follow-ups.
    summary = await listed(db_client, staff, "/v1/admin/followups/summary")
    assert home["followups_due"]["count"] == summary["due_today"] == 1


async def test_items_name_a_row_by_safe_facts_in_the_cards_order(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    seeded = await seed_board(db_session, world)
    reviewing, received, web = (
        seeded["waiting"][1],
        seeded["waiting"][0],
        seeded["waiting"][2],
    )
    category = await db_session.get(Category, world.category_id)
    assert category is not None
    plumbing = {"id": str(category.id), "slug": category.slug, "names": category.names}
    other = seeded["other_category"]
    electrical = {"id": str(other.id), "slug": other.slug, "names": other.names}
    empty = {
        "category": None,
        "city": None,
        "request_code": None,
        "topic": None,
        "first_name": None,
        "document_type": None,
    }

    body = await read(db_client, world.agent)
    home = cards(body)

    assert body["generated_at"] == "2031-04-20T12:00:00Z"
    # Requests: the one waiting longest first; the category and the ZIP's official city.
    waiting = home["requests_waiting"]
    assert ids(waiting) == [str(reviewing.id), str(received.id), str(web.id)]
    assert (waiting["oldest_at"], waiting["newest_at"]) == (
        "2031-04-20T10:00:00Z",
        "2031-04-20T10:02:00Z",
    )
    assert [item["label"] for item in waiting["items"]] == [
        {**empty, "category": plumbing, "city": CITY},
        {**empty, "category": plumbing, "city": CITY},
        {**empty, "city": CITY},  # not classified yet
    ]
    assert waiting["items"][0]["href_path"] == f"/admin/requests/{reviewing.id}"
    assert waiting["items"][0]["created_at"] == "2031-04-20T10:00:00Z"
    assert waiting["items"][0]["due_at"] is None
    # Disputes: the longest waiting first, by the request's code.
    first, second = seeded["disputes"]
    assert ids(home["disputes_open"]) == [str(first.id), str(second.id)]
    codes = [item["label"]["request_code"] for item in home["disputes_open"]["items"]]
    assert all(code.startswith("JF-") for code in codes)
    assert len(set(codes)) == 2
    assert home["disputes_open"]["items"][0]["label"] == {**empty, "request_code": codes[0]}
    assert home["disputes_open"]["items"][0]["href_path"] == f"/admin/disputes/{first.id}"
    # Pros: the newest first; the first name alone and the first category by slug.
    lena, omar = seeded["pros"]
    assert ids(home["pros_pending"]) == [str(omar.id), str(lena.id)]
    assert [item["label"] for item in home["pros_pending"]["items"]] == [
        {**empty, "first_name": "Omar"},
        {**empty, "first_name": "Lena", "category": electrical},
    ]
    assert home["pros_pending"]["items"][0]["href_path"] == f"/admin/pros/{omar.id}"
    # Documents: the newest first; each opens its pro.
    identity, insurance = seeded["documents"]
    assert ids(home["documents_review"]) == [str(insurance.id), str(identity.id)]
    assert [item["label"] for item in home["documents_review"]["items"]] == [
        {**empty, "first_name": "Lena", "document_type": "insurance"},
        {**empty, "first_name": "Lena", "document_type": "id"},
    ]
    assert {item["href_path"] for item in home["documents_review"]["items"]} == {
        f"/admin/pros/{lena.id}"
    }
    assert home["documents_review"]["target_seconds"] is None
    assert {item["badge"] for item in home["documents_review"]["items"]} == {None}
    # Tickets: the newest first, by topic.
    assert ids(home["support_open"]) == [str(t.id) for t in reversed(seeded["tickets"])]
    assert [item["label"] for item in home["support_open"]["items"]] == [
        {**empty, "topic": topic} for topic in ("other", "account", "safety", "payment")
    ]
    newest = seeded["tickets"][-1]
    assert home["support_open"]["items"][0]["href_path"] == f"/admin/support/{newest.id}"


async def test_a_card_shows_five_rows_and_counts_them_all(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    made = [
        await add_request(db_session, world, created_at=NOW - timedelta(minutes=minute))
        for minute in range(1, 8)
    ]
    tickets = [
        await add_ticket(db_session, world, created_at=NOW - timedelta(minutes=minute))
        for minute in range(1, 8)
    ]
    await db_session.commit()

    home = cards(await read(db_client, world.agent))

    waiting, support = home["requests_waiting"], home["support_open"]
    assert (waiting["count"], support["count"]) == (7, 7)
    # The five waiting longest; the five newest.
    assert ids(waiting) == [str(request.id) for request in reversed(made)][:5]
    assert ids(support) == [str(ticket.id) for ticket in tickets][:5]
    # The bounds are of every row, not of the five.
    assert (waiting["oldest_at"], waiting["newest_at"]) == (
        "2031-04-20T11:53:00Z",
        "2031-04-20T11:59:00Z",
    )
    assert (support["oldest_at"], support["newest_at"]) == (
        "2031-04-20T11:53:00Z",
        "2031-04-20T11:59:00Z",
    )


async def test_home_items_never_carry_contact_or_message_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Phones, emails, last names, the street, the typed city, the request's description, a
    ticket's message and a visitor's contact, a dispute's description, a follow-up's note and
    a pro's bio are all in the rows the board reads. None is in the answer or in the logs."""
    await seed_board(db_session, world)
    # A first name that shows a contact is not shown either.
    await add_pro(db_session, "call 305 555 0188", created_at=NOW)
    await db_session.commit()

    with caplog.at_level(logging.INFO):
        response = await db_client.get(PATH, headers=world.agent.headers)

    assert response.status_code == 200
    for leak in LEAKS:
        assert leak not in response.text, leak
        assert leak not in caplog.text, leak
    hidden = cards(response.json())["pros_pending"]["items"][0]
    assert hidden["label"]["first_name"] is None
    # The answer names rows by these keys only.
    for card in response.json()["cards"]:
        for item in card["items"]:
            assert set(item) == {"id", "label", "created_at", "due_at", "href_path", "badge"}
            assert set(item["label"]) == {
                "category",
                "city",
                "request_code",
                "topic",
                "first_name",
                "document_type",
            }


# --- Shape ---


async def test_unavailable_keys_present_from_day_one(
    db_client: httpx.AsyncClient, world: JobWorld
) -> None:
    body = await read(db_client, world.admin)

    assert [card["key"] for card in body["cards"]] == KEYS
    home = cards(body)
    for key in KEYS:
        unavailable = {
            "key": key,
            "available": False,
            "count": 0,
            "oldest_at": None,
            "newest_at": None,
            "target_seconds": None,
            "items": [],
        }
        if key in NOT_YET:
            assert home[key] == unavailable
        else:
            # An empty board: every other card answers, with nothing waiting.
            target = TARGETS.get(key)
            assert home[key] == {
                **unavailable,
                "available": True,
                "target_seconds": None if target is None else int(target.total_seconds()),
            }
    assert body["me"] == {"claimed_open": 0, "followups_due": 0, "resolved_today": 0}
    assert set(body) == {"generated_at", "version", "cards", "me"}


def test_the_targets_default_to_what_the_issue_sets() -> None:
    defaults = {name: field.default for name, field in Settings.model_fields.items()}

    assert (
        defaults["home_queue_target_minutes"],
        defaults["home_dispute_target_hours"],
        defaults["home_ticket_target_hours"],
        defaults["home_pro_pending_target_hours"],
    ) == (15, 24, 24, 48)


@pytest.mark.parametrize(
    ("name", "maximum", "unit_seconds", "card"),
    [
        ("home_queue_target_minutes", 43_200, 60, HomeCardKey.REQUESTS_WAITING),
        ("home_dispute_target_hours", 720, 3_600, HomeCardKey.DISPUTES_OPEN),
        ("home_ticket_target_hours", 720, 3_600, HomeCardKey.SUPPORT_OPEN),
        ("home_pro_pending_target_hours", 720, 3_600, HomeCardKey.PROS_PENDING),
    ],
)
def test_a_target_outside_one_unit_to_thirty_days_stops_the_api_from_starting(
    name: str,
    maximum: int,
    unit_seconds: int,
    card: HomeCardKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without the maximum a value past what a time span holds (10**15 minutes) was accepted:
    # the API started and every read of the home answered 500 (PR #790, Vault N2).
    assert maximum * unit_seconds == 30 * 24 * 3_600
    for refused in (0, maximum + 1, 10**15):
        with pytest.raises(ValidationError):
            make_settings(**{name: refused})
        # From the environment, where the deployed API reads it when it starts.
        monkeypatch.setenv(name.upper(), str(refused))
        with pytest.raises(ValidationError):
            make_settings()
        monkeypatch.delenv(name.upper())
    for accepted in (1, maximum):
        targets = HomeTargets.from_settings(make_settings(**{name: accepted}))
        assert targets.of(card) == timedelta(seconds=accepted * unit_seconds)


# --- The open requests nobody can work (#909) ---


async def held_by(
    session: AsyncSession, world: JobWorld, holder: Party, *statuses: RequestStatus, hours: int
) -> list[ServiceRequest]:
    """One request in each status, all held by `holder`: the first made `hours` ago, each of
    the others a minute later."""
    first = NOW - timedelta(hours=hours)
    return [
        await add_request(
            session,
            world,
            status,
            created_at=first + timedelta(minutes=n),
            assigned_agent_id=holder.id,
        )
        for n, status in enumerate(statuses)
    ]


async def test_an_admin_sees_the_open_requests_nobody_can_work_until_they_let_go_of_them(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """An agent keeps their requests when their manage_requests is turned off, or when they are
    deactivated: the oldest first, each with who holds it. A request someone can work, one
    nobody holds and one past open are not here. What the card counts is what one action lets
    go of, and then they wait like any other."""
    olga = await _user(db_session, UserRole.AGENT, first_name="Olga", last_name="Zqlast")
    await hold(db_session, olga, *(ALL_PERMISSIONS - {Permission.MANAGE_REQUESTS}))
    gabe = await _user(db_session, UserRole.AGENT, first_name="Gabe", status=UserStatus.SUSPENDED)
    received, reviewing, finding, ready = await held_by(
        db_session,
        world,
        olga,
        RequestStatus.RECEIVED,
        RequestStatus.REVIEWING,
        RequestStatus.FINDING_PRO,
        RequestStatus.QUOTE_READY,
        hours=2,
    )
    gabes = await held_by(
        db_session, world, gabe, RequestStatus.RECEIVED, RequestStatus.QUOTE_READY, hours=3
    )
    for holder in (world.agent, world.admin):
        await held_by(db_session, world, holder, RequestStatus.RECEIVED, hours=9)
    past_open = (RequestStatus.ACCEPTED, RequestStatus.EXPIRED, RequestStatus.CANCELLED)
    await held_by(db_session, world, olga, *past_open, hours=9)
    waiting = await add_request(db_session, world, created_at=NOW - timedelta(hours=9))
    await db_session.commit()

    before = await read(db_client, world.admin)

    category = await db_session.get_one(Category, world.category_id)
    card = cards(before)[UNATTENDED]
    assert {key: card[key] for key in card if key != "items"} == {
        "key": UNATTENDED,
        "available": True,
        "count": 6,
        "oldest_at": "2031-04-20T09:00:00Z",
        "newest_at": "2031-04-20T10:03:00Z",
        "target_seconds": None,
    }
    assert ids(card) == [str(r.id) for r in (*gabes, received, reviewing, finding)]
    assert [item["label"]["first_name"] for item in card["items"]] == ["Gabe"] * 2 + ["Olga"] * 3
    assert card["items"][2] == {
        "id": str(received.id),
        "label": {
            "category": {"id": str(category.id), "slug": category.slug, "names": category.names},
            "city": CITY,
            "request_code": None,
            "topic": None,
            "first_name": "Olga",
            "document_type": None,
        },
        "created_at": "2031-04-20T10:00:00Z",
        "due_at": None,
        "href_path": f"/admin/requests/{received.id}",
        "badge": None,
    }
    assert ids(cards(before)["requests_waiting"]) == [str(waiting.id)]

    released = await db_client.post(
        "/v1/admin/requests/release-unattended", headers=world.admin.headers
    )
    after = await read(db_client, world.admin)

    assert (released.status_code, released.json()) == (200, {"released": 6})
    assert (cards(after)[UNATTENDED]["count"], ids(cards(after)[UNATTENDED])) == (0, [])
    assert after["version"] != before["version"]
    assert ids(cards(after)["requests_waiting"]) == [
        str(r.id) for r in (waiting, gabes[0], received, reviewing)
    ]
    assert str(ready.id) not in ids(cards(after)["requests_waiting"])  # quoted: not the queue's


async def test_no_agent_sees_that_card_and_it_is_not_read_for_them(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """It is an admin's work: an agent, whatever they hold, lets go of their own requests only.
    Their version says nothing of it either."""
    idle = await _user(db_session, UserRole.AGENT, status=UserStatus.SUSPENDED)
    await hold(db_session, world.agent, *ALL_PERMISSIONS)
    seen, admins = await read(db_client, world.agent), await read(db_client, world.admin)
    await held_by(db_session, world, idle, RequestStatus.RECEIVED, hours=1)
    await db_session.commit()
    admins_now = await read(db_client, world.admin)
    repository, method = UNATTENDED_SOURCE
    monkeypatch.setattr(repository, method, broken)  # a read of it is logged as a failure

    with caplog.at_level(logging.WARNING):
        body = await read(db_client, world.agent)

    assert source_failures(caplog) == []
    assert [card["key"] for card in body["cards"]] == AGENT_KEYS
    assert body["version"] == seen["version"]
    assert cards(admins_now)[UNATTENDED]["count"] == 1
    assert admins_now["version"] != admins["version"]


async def test_that_card_failing_degrades_only_itself(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_board(db_session, world)
    healthy = cards(await read(db_client, world.admin))
    repository, method = UNATTENDED_SOURCE
    monkeypatch.setattr(repository, method, broken)

    home = cards(await read(db_client, world.admin))

    assert (home[UNATTENDED]["available"], home[UNATTENDED]["count"]) == (False, 0)
    assert {key: card for key, card in home.items() if key != UNATTENDED} == {
        key: card for key, card in healthy.items() if key != UNATTENDED
    }


# --- Counts, never amounts (#909) ---


def test_the_board_holds_no_amount_of_money(app: FastAPI) -> None:
    """Every active staff member reads the board, whatever they hold, and the business's totals
    are for admins and the agents with financial_actions: they are in the metrics alone. Money
    in this API is whole cents, so an amount would be a number no one has listed here."""
    schemas = app.openapi()["components"]["schemas"]
    reached, numbers = {"AdminHomeOut"}, set()
    todo = ["AdminHomeOut"]
    while todo:
        name = todo.pop()
        for field, spec in schemas[name].get("properties", {}).items():
            text = json.dumps(spec)
            if '"integer"' in text or '"number"' in text:
                numbers.add((name, field))
            found = set(re.findall(r"#/components/schemas/(\w+)", text)) - reached
            reached |= found
            todo += found

    assert {"HomeCard", "HomeItem", "HomeItemLabel", "HomeMe"} <= reached
    assert numbers == {
        ("HomeCard", "count"),
        ("HomeCard", "target_seconds"),
        ("HomeMe", "claimed_open"),
        ("HomeMe", "resolved_today"),
        ("HomeMe", "followups_due"),
    }


# --- What an agent may open (#724) ---

# The cards each permission opens, by hand and never from the code's own table: the disputes'
# card is everyone's, as their list and detail are.
OPENED_BY: Final[dict[Permission | None, tuple[str, ...]]] = {
    None: (),
    Permission.MANAGE_REQUESTS: ("requests_waiting", "requests_stalled", "followups_due"),
    Permission.APPROVE_PROS: ("pros_pending", "documents_review"),
    Permission.REVIEW_DOCUMENTS: ("pros_pending", "documents_review"),
    Permission.SUPPORT_CHAT: ("support_open", "chats_waiting"),
    Permission.FINANCIAL_ACTIONS: (),
    Permission.RESOLVE_DISPUTES: (),
    Permission.EDIT_PRO_FEE: (),
}
# The route the panel reads behind each page a row opens.
PAGE_ROUTES: Final = {
    "requests": "/v1/admin/requests/{}",
    "pros": "/v1/admin/pros/{}",
    "disputes": "/v1/admin/disputes/{}",
    "support": "/v1/admin/support/tickets/{}",
}
one_permission = pytest.mark.parametrize(
    "permission", list(OPENED_BY), ids=lambda permission: permission or "none"
)


async def hold(session: AsyncSession, agent: Party, *permissions: Permission | None) -> None:
    """The agent has these permissions from now on and no other."""
    await revoke_all(session, agent.id)
    await grant(session, agent.id, permissions=[p for p in permissions if p is not None])
    await session.commit()


@one_permission
async def test_an_agent_gets_the_cards_of_their_permissions_and_no_other_is_read(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    permission: Permission | None,
) -> None:
    await seed_board(db_session, world)
    await hold(db_session, world.agent, permission)
    asked: list[str] = []

    def noted(key: str, source: Any) -> Any:
        async def call(self: object, *args: object, **kwargs: object) -> Any:
            asked.append(key)
            return await source(self, *args, **kwargs)

        return call

    for key, (repository, method) in {**CARD_SOURCES, UNATTENDED: UNATTENDED_SOURCE}.items():
        monkeypatch.setattr(repository, method, noted(key, getattr(repository, method)))

    body = await read(db_client, world.agent)

    shown = [key for key in KEYS if key in (*OPENED_BY[permission], "disputes_open")]
    assert [(card["key"], card["count"]) for card in body["cards"]] == [
        (key, SEEDED_COUNTS.get(key, 0)) for key in shown
    ]
    assert asked == [key for key in shown if key in CARD_SOURCES]
    # Their own numbers of the queue are the queue's; what they closed today is theirs.
    own = 1 if permission is Permission.MANAGE_REQUESTS else None
    assert body["me"] == {"claimed_open": own, "followups_due": own, "resolved_today": 0}


async def test_an_admin_gets_every_card_with_no_permission_stored(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    body = await read(db_client, world.admin)

    assert [card["key"] for card in body["cards"]] == KEYS
    assert body["me"] == {"claimed_open": 0, "followups_due": 0, "resolved_today": 0}


@one_permission
async def test_a_row_is_on_an_agents_board_exactly_when_they_can_open_it(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    permission: Permission | None,
) -> None:
    """CARD_PERMISSIONS repeats what the routes ask for: here each row of the whole board is
    opened by the agent, and the two must agree."""
    await seed_board(db_session, world)
    whole = await read(db_client, world.agent)
    await hold(db_session, world.agent, permission)
    mine = cards(await read(db_client, world.agent))
    opened = []

    for card in whole["cards"]:
        for item in card["items"]:
            _, _, page, row_id = item["href_path"].split("/")
            response = await db_client.get(
                PAGE_ROUTES[page].format(row_id), headers=world.agent.headers
            )
            expected = 200 if card["key"] in mine else 403
            assert response.status_code == expected, (card["key"], response.text)
            opened.append(card["key"])

    assert set(opened) == set(CARD_SOURCES), "a card with no row proves nothing"


async def test_the_version_says_nothing_of_what_an_agent_cannot_open(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """It is a digest of the cards shown: of those alone, or its changes would tell."""
    await seed_board(db_session, world)
    await hold(db_session, world.agent, Permission.SUPPORT_CHAT)
    before = (await read(db_client, world.agent))["version"]
    request = await add_request(db_session, world)
    await add_followup(db_session, request, world.agent.id, NOW - timedelta(hours=2))
    await add_document(db_session, await add_pro(db_session, "Nova"), ProDocumentType.LICENSE)
    await db_session.commit()
    unseen = (await read(db_client, world.agent))["version"]
    await add_ticket(db_session, world)
    await db_session.commit()

    assert unseen == before
    assert (await read(db_client, world.agent))["version"] != before


async def test_without_the_permissions_there_is_no_board(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every other source that fails costs its own card. This one fails the whole read: a board
    of all the cards, or of none, would be a wrong answer."""
    await seed_board(db_session, world)
    monkeypatch.setattr(StaffPermissionRepository, "granted", broken)

    response = await db_client.get(PATH, headers=world.agent.headers)

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "Internal server error."}
    }


# --- Badges ---


@pytest.mark.parametrize("key", sorted(TARGETS))
async def test_urgent_badge_follows_targets(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    clock: Clock,
    key: str,
) -> None:
    """A row is urgent once it has waited longer than its card's target, by the server's
    clock; the response carries the target."""
    since = NOW - timedelta(days=1)
    if key == "requests_waiting":
        await add_request(db_session, world, created_at=since)
    elif key == "disputes_open":
        await add_dispute(db_session, world, created_at=since)
    elif key == "support_open":
        await add_ticket(db_session, world, created_at=since)
    else:
        await add_pro(db_session, "Lena", created_at=since)
    await db_session.commit()
    target = TARGETS[key]

    async def badge() -> str:
        card = cards(await read(db_client, world.agent))[key]
        assert card["target_seconds"] == int(target.total_seconds())
        badge: str = card["items"][0]["badge"]
        return badge

    clock.now = since + target
    assert await badge() == "new"
    clock.now = since + target + timedelta(seconds=1)
    assert await badge() == "urgent"


# --- The reader's own numbers ---


async def test_me_counts_the_readers_claims_and_what_they_closed_today(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Midnight in New York on the 20th is 04:00 UTC."""
    agent, admin = world.agent, world.admin
    for status in (
        RequestStatus.RECEIVED,
        RequestStatus.REVIEWING,
        RequestStatus.FINDING_PRO,
        RequestStatus.QUOTE_READY,
        RequestStatus.ACCEPTED,  # the job has its own flow
        RequestStatus.EXPIRED,
        RequestStatus.CANCELLED,
    ):
        await add_request(db_session, world, status, assigned_agent_id=agent.id)
    await add_request(db_session, world, assigned_agent_id=admin.id)
    midnight = datetime(2031, 4, 20, 4, 0, tzinfo=UTC)
    today = midnight + timedelta(hours=1)
    done, resolve = AuditAction.REQUEST_FOLLOWUP_DONE, AuditAction.DISPUTE_RESOLVE
    verify, ticket = AuditAction.PRO_PROFILE_SET_VERIFICATION, AuditAction.SUPPORT_TICKET_SET_STATUS
    # Counted: one of each, and the first second of the day.
    await add_audit(db_session, agent, done, {"done_at": "x"}, midnight)
    await add_audit(db_session, agent, resolve, {"status": "resolved"}, today)
    await add_audit(db_session, agent, verify, {"verification_status": "approved"}, today)
    await add_audit(db_session, agent, verify, {"verification_status": "rejected"}, today)
    await add_audit(db_session, agent, ticket, {"status": "closed"}, today)
    # Not counted: yesterday, another staff member, and what closes nothing.
    await add_audit(db_session, agent, done, {"done_at": "x"}, midnight - timedelta(seconds=1))
    await add_audit(db_session, admin, resolve, {"status": "resolved"}, today)
    await add_audit(db_session, agent, verify, {"verification_status": "pending"}, today)
    await add_audit(db_session, agent, ticket, {"status": "in_progress"}, today)
    await add_audit(db_session, agent, ticket, {"status": "open"}, today)
    await add_audit(db_session, agent, AuditAction.REQUEST_CLAIM, {"status": "closed"}, today)
    await add_audit(db_session, agent, AuditAction.DISPUTE_READ, {}, today)
    await db_session.commit()

    assert (await read(db_client, agent))["me"] == {
        "claimed_open": 4,
        "followups_due": 0,
        "resolved_today": 5,
    }
    assert (await read(db_client, admin))["me"] == {
        "claimed_open": 1,
        "followups_due": 0,
        "resolved_today": 1,
    }


# --- The version ---


async def test_version_changes_on_new_request_dispute_ticket_pro_and_claim_and_is_stable_otherwise(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, clock: Clock
) -> None:
    staff = world.agent
    await seed_board(db_session, world)
    seen: list[str] = []

    async def version() -> str:
        value: str = (await read(db_client, staff))["version"]
        return value

    async def changed() -> None:
        await db_session.commit()
        now = await version()
        assert now not in seen
        assert await version() == now  # and it holds until the next change
        seen.append(now)

    first = await read(db_client, staff)
    seen.append(first["version"])
    assert len(first["version"]) == 32
    # Stable: nothing changed, whatever the time, even once a row turned urgent.
    clock.now = NOW + timedelta(days=2)
    later = await read(db_client, staff)
    assert later["version"] == first["version"]
    assert later["generated_at"] != first["generated_at"]
    assert later["cards"] != first["cards"]  # the badges moved
    # Stable: what no card holds. A request someone else holds, a closed ticket, a rejected
    # pro, a resolved dispute, an approved document, another staff member's follow-up.
    request = await add_request(db_session, world, assigned_agent_id=world.admin.id)
    await add_ticket(db_session, world, status=TicketStatus.CLOSED)
    rejected = await add_pro(db_session, "Nope", status=ProVerificationStatus.REJECTED)
    await add_dispute(db_session, world, resolved=True)
    await add_document(db_session, rejected, ProDocumentType.ID, status=ProDocumentStatus.APPROVED)
    await add_followup(db_session, request, world.admin.id, NOW)
    await db_session.commit()
    assert await version() == first["version"]

    new_request = await add_request(db_session, world)
    await changed()
    await add_dispute(db_session, world)
    await changed()
    ticket = await add_ticket(db_session, world)
    await changed()
    pro = await add_pro(db_session, "Nova")
    await changed()
    await add_document(db_session, pro, ProDocumentType.ID)
    await changed()
    await add_followup(db_session, request, staff.id, NOW)
    await changed()
    # A claim is taken: through the queue's own route.
    claim = await db_client.post(
        f"/v1/admin/requests/{new_request.id}/claim", headers=staff.headers
    )
    assert claim.status_code == 200, claim.text
    await changed()
    # An item is resolved: the ticket is closed.
    await db_session.execute(
        update(SupportTicket)
        .where(SupportTicket.id == ticket.id)
        .values(status=TicketStatus.CLOSED, closed_at=NOW)
    )
    await changed()
    assert len(set(seen)) == len(seen) == 9


# --- A source that fails ---

# Each card's own statement (the repository method the board reads it through).
CARD_SOURCES: Final = {
    "requests_waiting": (RequestQueueRepository, "waiting_board"),
    "followups_due": (FollowupRepository, "due_board"),
    "pros_pending": (ProProfileRepository, "pending_board"),
    "documents_review": (ProDocumentRepository, "pending_board"),
    "disputes_open": (DisputeRepository, "open_board"),
    "support_open": (SupportTicketRepository, "open_board"),
}
UNATTENDED_SOURCE: Final = (RequestQueueRepository, "unattended_board")
SEEDED_COUNTS: Final = {
    "requests_waiting": 3,
    "followups_due": 1,
    "pros_pending": 2,
    "documents_review": 2,
    "disputes_open": 2,
    "support_open": 4,
}


async def broken(self: Any, *args: object, **kwargs: object) -> None:
    """A statement Postgres refuses, for real: it leaves the transaction aborted, as a
    missing column or a cancelled statement would."""
    await self._session.execute(text("SELECT 1 / 0"))


def source_failures(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record for record in caplog.records if record.getMessage() == "admin_home_source_failed"
    ]


@pytest.mark.parametrize("failing", sorted(CARD_SOURCES))
async def test_one_failing_card_degrades_only_itself(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failing: str,
) -> None:
    await seed_board(db_session, world)
    healthy = await read(db_client, world.agent)
    repository, method = CARD_SOURCES[failing]
    monkeypatch.setattr(repository, method, broken)

    with caplog.at_level(logging.WARNING):
        response = await db_client.get(PATH, headers=world.agent.headers)

    assert response.status_code == 200, response.text
    body = response.json()
    home, before = cards(body), cards(healthy)
    assert home[failing] == {
        **before[failing],
        "available": False,
        "count": 0,
        "oldest_at": None,
        "newest_at": None,
        "items": [],
    }
    # Every other card answers as it did, the ones read after the failure included, names and
    # all: the failed statement's transaction did not take them with it.
    for key in AGENT_KEYS:
        if key != failing:
            assert home[key] == before[key], key
            assert home[key]["count"] == SEEDED_COUNTS.get(key, 0)
    assert body["me"] == {
        **healthy["me"],
        "followups_due": None if failing == "followups_due" else 1,
    }
    assert body["version"] != healthy["version"]
    # One warning: the source, who read, and the error's class and SQLSTATE. No statement.
    (record,) = source_failures(caplog)
    assert record.levelno == logging.WARNING
    assert (record.__dict__["source"], record.__dict__["staff_id"]) == (
        failing,
        str(world.agent.id),
    )
    assert (record.__dict__["error"], record.__dict__["sqlstate"]) == ("DBAPIError", "22012")
    assert "SELECT" not in caplog.text
    # The next read is whole again.
    monkeypatch.undo()
    assert cards(await read(db_client, world.agent)) == before


@pytest.mark.parametrize(
    ("source", "repository", "method", "lost"),
    [
        ("categories", CategoryRepository, "get_many", "category"),
        ("cities", ServiceAreaRepository, "active_cities", "city"),
        ("first_names", UserRepository, "names", "first_name"),
    ],
)
async def test_a_failing_name_lookup_leaves_only_its_fact_empty(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: str,
    repository: type,
    method: str,
    lost: str,
) -> None:
    await seed_board(db_session, world)
    healthy = await read(db_client, world.agent)
    monkeypatch.setattr(repository, method, broken)

    with caplog.at_level(logging.WARNING):
        body = await read(db_client, world.agent)

    def without(body: dict[str, Any]) -> list[Any]:
        return [
            [{**item, "label": {**item["label"], lost: None}} for item in card["items"]]
            for card in body["cards"]
        ]

    assert [(card["key"], card["available"], card["count"]) for card in body["cards"]] == [
        (card["key"], card["available"], card["count"]) for card in healthy["cards"]
    ]
    assert body["cards"] != healthy["cards"]
    assert [card["items"] for card in body["cards"]] == without(healthy)
    assert (body["version"], body["me"]) == (healthy["version"], healthy["me"])
    assert [record.__dict__["source"] for record in source_failures(caplog)] == [source]


async def test_failing_own_numbers_are_null_and_the_cards_still_answer(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await seed_board(db_session, world)
    healthy = await read(db_client, world.agent)
    monkeypatch.setattr(HomeRepository, "own_numbers", broken)

    with caplog.at_level(logging.WARNING):
        body = await read(db_client, world.agent)

    assert body["cards"] == healthy["cards"]
    assert body["me"] == {"claimed_open": None, "followups_due": 1, "resolved_today": None}
    assert [record.__dict__["source"] for record in source_failures(caplog)] == ["me"]


async def test_a_failure_that_is_not_the_databases_degrades_the_card_too(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await seed_board(db_session, world)

    async def crash(self: object, *args: object, **kwargs: object) -> None:
        raise RuntimeError(f"boom {CUSTOMER_EMAIL}")

    monkeypatch.setattr(DisputeRepository, "open_board", crash)

    with caplog.at_level(logging.WARNING):
        home = cards(await read(db_client, world.agent))

    assert (home["disputes_open"]["available"], home["disputes_open"]["count"]) == (False, 0)
    assert home["support_open"]["count"] == 4
    (record,) = source_failures(caplog)
    assert record.__dict__["error"] == "RuntimeError"
    assert CUSTOMER_EMAIL not in caplog.text  # the error's own words are not logged


# --- Cost ---


class Statements:
    """Every statement the connection runs, without the savepoints the test session wraps
    its transactions in."""

    def __init__(self) -> None:
        self.all: list[str] = []

    def record(self, *args: Any) -> None:
        statement: str = args[2]
        if not statement.lstrip().upper().startswith(("SAVEPOINT", "RELEASE", "ROLLBACK")):
            self.all.append(statement)


def staff_account(world: JobWorld, role: UserRole = UserRole.AGENT) -> UserAccount:
    """The world's agent, or its admin, as the route hands it to the service."""
    return UserAccount(
        id=world.agent.id if role is UserRole.AGENT else world.admin.id,
        email="staff@x.com",
        role=role,
        locale="en",
        status=UserStatus.ACTIVE,
        public_code="AAAAAAAA",
        created_at=NOW,
    )


async def with_a_session(session: AsyncSession, party: Party, role: UserRole) -> Party:
    """The same person with a token as the API issues it: it names a live session (#161)."""
    family = uuid.uuid4()
    session.add(
        RefreshToken(
            user_id=party.id,
            family_id=family,
            token_hash=family.hex * 2,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
    )
    await session.commit()
    return Party(party.id, headers_for(party.id, role, family))


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.ADMIN])
async def test_home_statement_budget(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    settings: Settings,
    clock: Clock,
    role: UserRole,
) -> None:
    """At most 12 statements of the board's own, where every card has rows and every name is
    read; and not one more with more rows. An admin's: one card more, and no permission to
    read. The request takes two more, for its token: the account and its session."""
    party = world.agent if role is UserRole.AGENT else world.admin
    reader = await with_a_session(db_session, party, role)
    seeded = await seed_board(db_session, world)
    idle = await _user(db_session, UserRole.AGENT, status=UserStatus.SUSPENDED)
    await add_request(db_session, world, assigned_agent_id=idle.id)
    await add_followup(db_session, seeded["held"], world.admin.id, NOW - timedelta(hours=1))
    await db_session.commit()
    connection = await db_session.connection()
    counted = Statements()

    async def cost_of_a_read() -> int:
        counted.all.clear()
        event.listen(connection.sync_connection, "before_cursor_execute", counted.record)
        try:
            body = await read(db_client, reader)
        finally:
            event.remove(connection.sync_connection, "before_cursor_execute", counted.record)
        # A busy board: every card that has a source holds rows.
        assert [card["key"] for card in body["cards"]] == (
            AGENT_KEYS if role is UserRole.AGENT else KEYS
        )
        assert all(card["items"] for card in body["cards"] if card["key"] not in NOT_YET)
        return len(counted.all)

    busy = await cost_of_a_read()
    statements = list(counted.all)
    # Read-only: nothing but SELECTs.
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    # The service's own share: the agent's permissions or the admin's seventh card, the six
    # others, the reader's numbers and three names.
    counted.all.clear()
    event.listen(connection.sync_connection, "before_cursor_execute", counted.record)
    try:
        service = AdminHomeService(db_session, HomeConfig.from_settings(settings), clock)
        await service.read(staff_account(world, role))
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", counted.record)
    assert len(counted.all) == 11, counted.all  # 12 is the most it may be (#777)
    assert busy == 11 + 2, statements
    # No N+1: seven more rows on every card cost nothing.
    for _ in range(7):
        request = await add_request(db_session, world)
        await add_request(db_session, world, assigned_agent_id=idle.id)
        await add_followup(db_session, request, reader.id, NOW - timedelta(hours=1))
        await add_dispute(db_session, world)
        await add_ticket(db_session, world)
        pro = await add_pro(db_session, "Nova", category_ids=(world.category_id,))
        await add_document(db_session, pro, ProDocumentType.LICENSE)
    await db_session.commit()
    assert await cost_of_a_read() == busy


async def test_home_reads_in_a_transaction_that_cannot_write(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Postgres itself refuses any write here (SQLSTATE 25006): the board still answers
    whole."""
    await seed_board(db_session, world)
    writable = await read(db_client, world.agent)
    bind = db_session.bind
    assert isinstance(bind, AsyncConnection)
    await bind.execute(text("SET TRANSACTION READ ONLY"))

    read_only = await read(db_client, world.agent)

    assert read_only == writable
    assert all(card["available"] for card in read_only["cards"] if card["key"] not in NOT_YET)


async def test_the_read_ends_its_transaction(
    db_session: AsyncSession, world: JobWorld, settings: Settings, clock: Clock
) -> None:
    """The board only reads: with its answer in hand it leaves no transaction of the session
    open, so nothing holds a snapshot while the answer is written out."""
    await seed_board(db_session, world)
    service = AdminHomeService(db_session, HomeConfig.from_settings(settings), clock)

    board = await service.read(staff_account(world))

    assert not db_session.in_transaction()
    assert all(card.available for card in board.cards if card.key.value not in NOT_YET)
