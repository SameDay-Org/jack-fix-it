"""The admins' search of the whole audit log (#727): GET /v1/admin/audit."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.config import Settings
from app.modules.audit.models import AuditLog
from app.modules.audit.types import AuditAction, AuditEntityType
from app.modules.jobs.models import JobStatus
from app.modules.staff.types import ALL_PERMISSIONS
from app.modules.support.models import TicketTopic
from app.modules.users.models import User
from app.modules.users.types import UserStatus
from tests.activity_rows import (
    ADMIN_LAST,
    ADMIN_NAME,
    AGENT_LAST,
    AGENT_NAME,
    NOON,
    NOTE_SHOWN,
    RESOLUTION_NOTE,
    ZONE,
    add_ticket,
    build_staffed_world,
    code_of,
    read,
    read_all,
    read_lines,
    wrote,
)
from tests.audit_helpers import audit_rows
from tests.conftest import make_settings
from tests.job_world import CUSTOMER_FIRST, LEAKS, JobWorld, make_job
from tests.staff_helpers import grant, revoke_all

PATH: Final = "/v1/admin/audit"
SECOND: Final = timedelta(seconds=1)
HOUR: Final = timedelta(hours=1)
CLAIM: Final = AuditAction.REQUEST_CLAIM
MESSAGE: Final = AuditAction.SUPPORT_CHAT_MESSAGE_SENT
CHAT: Final = AuditEntityType.SUPPORT_CHAT
FORBIDDEN = {"error": {"code": "forbidden", "message": "You do not have access to this resource."}}


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        business_time_zone=ZONE, request_list_default_limit=4, request_list_max_limit=30
    )


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_staffed_world(db_session)


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


async def test_only_admins_search_the_log(db_client: httpx.AsyncClient, world: JobWorld) -> None:
    anonymous = await db_client.get(PATH)
    refused = [
        await db_client.get(PATH, headers=party.headers)
        for party in (world.customer, world.pro, world.agent)
    ]
    answered = await db_client.get(PATH, headers=world.admin.headers)

    assert anonymous.status_code == 401
    assert [(r.status_code, r.json()) for r in refused] == [(403, FORBIDDEN)] * 3
    assert (answered.status_code, answered.json()) == (200, {"items": [], "next_cursor": None})
    for response in (anonymous, *refused, answered):
        assert response.headers["cache-control"] == "no-store"


async def test_the_changes_of_one_agent_are_listed_in_the_order_they_were_made(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Each change starts from what the one before it left: the list follows that chain (#871)."""
    await revoke_all(db_session, world.agent.id)
    await grant(db_session, world.agent.id, permissions=ALL_PERMISSIONS)
    for permission in sorted(ALL_PERMISSIONS):
        turned_off = await db_client.put(
            f"/v1/admin/agents/{world.agent.id}/permissions/{permission}",
            json={"granted": False},
            headers=world.admin.headers,
        )
        assert turned_off.status_code == 200, turned_off.text

    listed = await read_all(
        db_client, world.admin, PATH, action=AuditAction.STAFF_SET_PERMISSION.value
    )

    statement = select(AuditLog.id, AuditLog.before, AuditLog.after)
    states = {str(row.id): row for row in (await db_session.execute(statement)).all()}
    newest_first = [states[item] for item in ids(listed)]
    assert len(newest_first) == len(ALL_PERMISSIONS)
    assert newest_first[0].after == {"permissions": ""}
    for later, earlier in pairwise(newest_first):
        assert later.before == earlier.after


async def test_the_search_reads_everyones_rows_and_says_who_wrote_each(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Staff, and the customers and pros whose own actions the log holds."""
    job = await make_job(db_session, world, JobStatus.CANCELLED)
    deleted = await wrote(
        db_session,
        world.other_customer,
        AuditAction.ACCOUNT_DELETE,
        AuditEntityType.USER,
        world.other_customer.id,
        at=NOON - 3 * HOUR,
    )
    customer = await wrote(
        db_session,
        world.customer,
        AuditAction.JOB_CANCEL,
        AuditEntityType.JOB,
        job.id,
        at=NOON - 2 * HOUR,
        after={"status": "cancelled", "cancelled_by": "customer"},
    )
    agent = await wrote(db_session, world.agent, CLAIM, at=NOON - HOUR)
    admin = await wrote(db_session, world.admin, AuditAction.STAFF_DEACTIVATE, at=NOON)
    await db_session.execute(
        update(User)
        .where(User.id == world.other_customer.id)
        .values(status=UserStatus.DELETED, deleted_at=NOON)
    )

    response = await db_client.get(PATH, headers=world.admin.headers)

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    gone = {
        "id": str(world.other_customer.id),
        "name": None,
        "role": "customer",
        "deleted": True,
    }
    assert [(item["id"], item["actor"]) for item in items] == [
        (
            admin,
            {"id": str(world.admin.id), "name": ADMIN_NAME, "role": "admin", "deleted": False},
        ),
        (
            agent,
            {"id": str(world.agent.id), "name": AGENT_NAME, "role": "agent", "deleted": False},
        ),
        (
            customer,
            {"id": str(world.customer.id), "name": "Ana P.", "role": "customer", "deleted": False},
        ),
        (deleted, gone),
    ]
    assert {key: value for key, value in items[2].items() if key != "actor"} == {
        "id": customer,
        "created_at": "2031-04-20T15:00:00Z",
        "action": "job.cancel",
        "kind": None,
        "status": "cancelled",
        "entity_type": "job",
        "entity_id": str(job.id),
        "reason": None,
        "subject": {
            "pro": None,
            "request": {
                "id": str(job.request_id),
                "code": await code_of(db_session, job.request_id),
            },
            "dispute": None,
            "ticket_topic": None,
            "account": None,
        },
    }
    assert items[3]["subject"]["account"] == gone
    for private in (*LEAKS, ADMIN_LAST, AGENT_LAST, "zq727-before", "re_zq727after"):
        assert private not in response.text


async def test_the_filters_add_up(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    request, other = uuid.uuid4(), uuid.uuid4()
    thing = AuditEntityType.SERVICE_REQUEST
    release = AuditAction.REQUEST_RELEASE
    claimed = await wrote(db_session, world.agent, CLAIM, thing, request, at=NOON)
    released = await wrote(db_session, world.agent, release, thing, request, at=NOON - HOUR)
    by_admin = await wrote(db_session, world.admin, CLAIM, thing, request, at=NOON - 2 * HOUR)
    elsewhere = await wrote(db_session, world.agent, CLAIM, thing, other, at=NOON - 3 * HOUR)
    # The same id under another type is another thing.
    twin = await wrote(
        db_session, world.agent, AuditAction.JOB_TRANSFER_READ, AuditEntityType.JOB, request
    )
    agent, about = str(world.agent.id), str(request)

    for query, expected in (
        ({}, {claimed, released, by_admin, elsewhere, twin}),
        ({"action": "service_request.claim"}, {claimed, by_admin, elsewhere}),
        ({"actor_id": agent}, {claimed, released, elsewhere, twin}),
        ({"entity_type": "service_request"}, {claimed, released, by_admin, elsewhere}),
        ({"entity_id": about}, {claimed, released, by_admin, twin}),
        ({"entity_type": "service_request", "entity_id": about}, {claimed, released, by_admin}),
        (
            {"action": "service_request.claim", "actor_id": agent, "entity_id": about},
            {claimed},
        ),
        ({"action": "service_request.release", "actor_id": str(world.admin.id)}, set()),
    ):
        assert set(ids(await read_all(db_client, world.admin, PATH, **query))) == expected, query


async def test_the_days_are_whole_and_the_business_time_zones(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """9 March 2031 in Chicago, the day the clocks go forward: 06:00Z to 05:00Z."""
    start = datetime(2031, 3, 9, 6, tzinfo=UTC)
    end = datetime(2031, 3, 10, 5, tzinfo=UTC)
    _, opens, closes, after = [
        await wrote(db_session, world.agent, CLAIM, at=at)
        for at in (start - SECOND, start, end - SECOND, end)
    ]

    day = await read(db_client, world.admin, PATH, **{"from": "2031-03-09", "to": "2031-03-09"})
    since = await read(db_client, world.admin, PATH, **{"from": "2031-03-09"})

    assert ids(day["items"]) == [closes, opens]
    assert ids(since["items"]) == [after, closes, opens]


# --- The live support chat's messages (the Vault's N3 on PR #839) ---


async def test_chat_messages_are_hidden_until_asked_for_and_can_be_read_alone(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """One message is one row: by default they would bury everything else, the chat's own
    accept, close and hand-over included."""
    chat = uuid.uuid4()
    messages = {await wrote(db_session, world.agent, MESSAGE, CHAT, chat) for _ in range(6)}
    others = {
        await wrote(db_session, world.agent, action, CHAT, chat)
        for action in (
            AuditAction.SUPPORT_CHAT_ACCEPT,
            AuditAction.SUPPORT_CHAT_CLOSE,
            AuditAction.SUPPORT_CHAT_REASSIGN,
            CLAIM,
        )
    }

    async def found(**query: Any) -> set[str]:
        return set(ids(await read_all(db_client, world.admin, PATH, **query)))

    assert await found() == others
    assert await found(include_chat_messages=False) == others
    assert await found(include_chat_messages=True) == others | messages
    assert await found(action=MESSAGE.value) == messages
    assert await found(action=MESSAGE.value, include_chat_messages=False) == messages
    # The same rule whatever else is asked.
    assert await found(entity_type="support_chat", entity_id=str(chat)) == others
    # Hidden before the page is cut: they never empty one.
    assert len((await read(db_client, world.admin, PATH))["items"]) == 4


def test_every_action_can_be_searched_for(app: FastAPI) -> None:
    """The published list of actions is the log's own, so the panel's filter offers them all."""
    schema = app.openapi()
    search = schema["paths"][PATH]["get"]
    published = set(schema["components"]["schemas"]["AuditAction"]["enum"])

    assert published == {action.value for action in AuditAction}
    assert published >= {
        "support_chat.accept",
        "support_chat.message_sent",
        "support_chat.close",
        "support_chat.reassign",
    }
    assert set(search["responses"]) >= {"200", "401", "403", "422"}
    assert {parameter["name"] for parameter in search["parameters"]} == {
        "action",
        "actor_id",
        "entity_type",
        "entity_id",
        "from",
        "to",
        "include_chat_messages",
        "limit",
        "cursor",
    }


# --- The list itself ---


async def test_the_pages_keep_the_filters_and_the_order(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    claims = []
    for _ in range(5):  # all of one instant: the order they were written in places them (#981)
        claims.append(await wrote(db_session, world.agent, CLAIM))
        await wrote(db_session, world.agent, AuditAction.REQUEST_RELEASE)

    found = await read_all(db_client, world.admin, PATH, limit=2, action="service_request.claim")

    assert ids(found) == claims[::-1]


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ({"action": "service_request.made_up"}, "validation_error"),
        ({"entity_type": "service_requests"}, "validation_error"),
        ({"entity_id": "7"}, "validation_error"),
        ({"actor_id": "me"}, "validation_error"),
        ({"cursor": "!!"}, "validation_error"),
        ({"limit": "0"}, "validation_error"),
        ({"include_chat_messages": "some"}, "validation_error"),
        ({"from": "2031-04-21", "to": "2031-04-20"}, "invalid_range"),
    ],
    ids=lambda value: value if isinstance(value, str) else next(iter(value)),
)
async def test_what_the_search_cannot_read_is_a_422(
    db_client: httpx.AsyncClient, world: JobWorld, query: dict[str, str], code: str
) -> None:
    response = await db_client.get(PATH, params=query, headers=world.admin.headers)

    assert (response.status_code, response.json()["error"]["code"]) == (422, code)
    assert response.headers["cache-control"] == "no-store"


async def test_a_row_recorded_by_hand_is_read_like_any_other(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """The money runbook inserts rows with names AuditAction does not have
    (docs/stripe-money.md), and the log may hold older ones no code knows. An admin types their
    reason in SQL, where nothing masks it."""
    known = await wrote(
        db_session,
        world.admin,
        "dispute.refund_reconciled",
        AuditEntityType.DISPUTE,
        reason=RESOLUTION_NOTE,
    )
    unknown = await wrote(db_session, world.admin, "made.up", at=NOON - SECOND)

    items = (await read(db_client, world.admin, PATH))["items"]

    assert [(item["id"], item["action"], item["kind"], item["reason"]) for item in items] == [
        (known, "dispute.refund_reconciled", "disputes", NOTE_SHOWN),
        (unknown, "made.up", None, None),
    ]


async def test_a_row_the_system_wrote_names_nobody(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """A person's email answer, stored on their ticket (#878): the only row with no actor. It
    says the ticket went back to open, which no other row does."""
    ticket = await add_ticket(db_session, TicketTopic.PAYMENT)
    row = await wrote(
        db_session,
        None,
        AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE,
        AuditEntityType.SUPPORT_TICKET,
        ticket,
        after={"status": "open", "inbound_message_id": str(uuid.uuid4()), "attachments": 1},
    )
    by_staff = await wrote(db_session, world.agent, CLAIM, at=NOON - SECOND)

    (answer, claim) = (await read(db_client, world.admin, PATH))["items"]

    assert (answer["id"], answer["actor"]) == (row, None)
    assert (answer["kind"], answer["status"]) == ("support", "open")
    assert answer["subject"]["ticket_topic"] == "payment"
    assert (claim["id"], claim["actor"]["id"]) == (by_staff, str(world.agent.id))


async def test_a_search_writes_nothing_and_logs_who_searched_for_what(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Not audited: Postgres itself refuses a write here (SQLSTATE 25006), and it answers."""
    chat = uuid.uuid4()
    await wrote(db_session, world.customer, AuditAction.JOB_CANCEL, reason="zq727 reason")
    before = await audit_rows(db_session)
    bind = db_session.bind
    assert isinstance(bind, AsyncConnection)
    await bind.execute(text("SET TRANSACTION READ ONLY"))

    with caplog.at_level(logging.INFO):
        found = await read(db_client, world.admin, PATH, actor_id=str(world.customer.id))
        await read(
            db_client,
            world.admin,
            PATH,
            action=MESSAGE.value,
            entity_type=CHAT.value,
            entity_id=str(chat),
            **{"from": "2031-04-20", "to": "2031-04-21"},
        )

    assert len(found["items"]) == 1
    assert await audit_rows(db_session) == before
    search = {"admin_id": str(world.admin.id), "read": "search", "include_chat_messages": False}
    assert read_lines(caplog) == [
        {**search, "actor_id": str(world.customer.id), "rows": 1},
        {
            **search,
            "action": "support_chat.message_sent",
            "entity_type": "support_chat",
            "entity_id": str(chat),
            "first_day": "2031-04-20",
            "last_day": "2031-04-21",
            "rows": 0,
        },
    ]
    for private in (*LEAKS, CUSTOMER_FIRST, ADMIN_NAME, "zq727 reason"):
        assert private not in caplog.text
