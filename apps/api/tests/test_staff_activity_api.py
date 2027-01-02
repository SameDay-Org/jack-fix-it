"""What an admin reads of one staff member (#727): GET /v1/admin/agents/{id}/activity and
GET /v1/admin/agents/{id}/summary. The tests that take `name` read the search of the whole log
too (GET /v1/admin/audit), which answers everyone's rows."""

import base64
import logging
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.config import Settings
from app.modules.audit import service as audit_service
from app.modules.audit.types import AuditAction, AuditEntityType
from app.modules.disputes.models import DisputeResolution
from app.modules.jobs.models import JobStatus
from app.modules.support.models import TicketTopic
from app.modules.users.models import User
from app.modules.users.types import UserStatus
from app.redaction import RedactionResult, redact_contacts
from tests.activity_rows import (
    ADMIN_LAST,
    AGENT_LAST,
    AGENT_NAME,
    CHAT_SUBJECT,
    DISPUTE_TEXT,
    NOON,
    NOTE_EMAIL,
    NOTE_PHONE,
    NOTE_SHOWN,
    RESOLUTION_NOTE,
    TICKET_TEXT,
    VISITOR_EMAIL,
    VISITOR_NAME,
    ZONE,
    add_chat,
    add_dispute,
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
from tests.job_world import CUSTOMER_FIRST, LEAKS, JobWorld, Party, make_job
from tests.test_activity_kinds import KINDS, NO_KIND, SETS_STATUS

PAGE: Final = 4  # the list's default page size here, from the setting
MOST: Final = 30  # and its maximum
SECOND: Final = timedelta(seconds=1)
HOUR: Final = timedelta(hours=1)
CLAIM: Final = AuditAction.REQUEST_CLAIM
MESSAGE: Final = AuditAction.SUPPORT_CHAT_MESSAGE_SENT
NOTHING: Final = {
    "pro": None,
    "request": None,
    "dispute": None,
    "ticket_topic": None,
    "account": None,
}
LONG_NOTE: Final = "zq727 agreed after a second visit. " * 26  # a dispute's takes 1,000 characters
FORBIDDEN = {"error": {"code": "forbidden", "message": "You do not have access to this resource."}}
NOT_FOUND = {"error": {"code": "not_found", "message": "Resource not found."}}
# What the rows' own before and after hold (tests.activity_rows), the contacts in their reasons,
# and private names, contacts and texts of the world: no list and no log line below shows any.
PRIVATE: Final = (
    *LEAKS,
    CUSTOMER_FIRST,
    ADMIN_LAST,
    AGENT_LAST,
    "Pérez",
    "zq727-before",
    "re_zq727after",
    DISPUTE_TEXT,
    TICKET_TEXT,
    CHAT_SUBJECT,
    VISITOR_NAME,
    VISITOR_EMAIL,
    NOTE_PHONE,
    NOTE_EMAIL,
)


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        business_time_zone=ZONE, request_list_default_limit=PAGE, request_list_max_limit=MOST
    )


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_staffed_world(db_session)


def activity(person_id: uuid.UUID) -> str:
    return f"/v1/admin/agents/{person_id}/activity"


def summary(person_id: uuid.UUID) -> str:
    return f"/v1/admin/agents/{person_id}/summary"


def the_list(name: str, person_id: uuid.UUID) -> str:
    """One of the two lists that answer this person's rows."""
    return {"activity": activity(person_id), "search": "/v1/admin/audit"}[name]


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


def cursor(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


# --- Who ---


async def test_only_admins_read_what_a_staff_member_did(
    db_client: httpx.AsyncClient, world: JobWorld
) -> None:
    """An agent does not, not even their own rows."""
    for path in (activity(world.agent.id), summary(world.agent.id)):
        anonymous = await db_client.get(path)
        refused = [
            await db_client.get(path, headers=party.headers)
            for party in (world.customer, world.pro, world.agent)
        ]
        answered = await db_client.get(path, headers=world.admin.headers)

        assert anonymous.status_code == 401
        assert [(r.status_code, r.json()) for r in refused] == [(403, FORBIDDEN)] * 3
        assert answered.status_code == 200
        for response in (anonymous, *refused, answered):
            assert response.headers["cache-control"] == "no-store"


async def test_only_staff_have_an_activity_and_a_deactivated_agents_stays(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    row = await wrote(db_session, world.agent, CLAIM)
    await db_session.execute(
        update(User).where(User.id == world.agent.id).values(status=UserStatus.SUSPENDED)
    )

    assert ids((await read(db_client, world.admin, activity(world.agent.id)))["items"]) == [row]
    assert (await read(db_client, world.admin, summary(world.agent.id)))["counts"]["requests"] == 1
    # An admin is staff too, the reader included.
    assert (await read(db_client, world.admin, activity(world.admin.id)))["items"] == []
    for stranger in (world.customer.id, world.pro.id, uuid.uuid4()):
        for path in (activity(stranger), summary(stranger)):
            response = await db_client.get(path, headers=world.admin.headers)
            assert (response.status_code, response.json()) == (404, NOT_FOUND)
            assert response.headers["cache-control"] == "no-store"


# --- The list ---


async def test_the_activity_is_what_they_did_newest_first(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    agent, admin = world.agent, world.admin
    reason = "<b>Blurry</b> photo."
    first = await wrote(
        db_session,
        agent,
        AuditAction.PRO_PROFILE_SET_VERIFICATION,
        AuditEntityType.PRO_PROFILE,
        world.pro.profile_id,
        at=NOON - 2 * HOUR,
        after={"verification_status": "rejected"},
        reason=reason,
    )
    last = await wrote(db_session, agent, CLAIM, at=NOON)
    between = await wrote(
        db_session,
        agent,
        AuditAction.SUPPORT_TICKET_SET_STATUS,
        AuditEntityType.SUPPORT_TICKET,
        at=NOON - HOUR,
        after={"status": "closed"},
    )
    await wrote(db_session, admin, CLAIM, at=NOON)  # someone else's

    body = await read(db_client, admin, activity(agent.id))

    assert ids(body["items"]) == [last, between, first]
    assert body["next_cursor"] is None
    assert [item["status"] for item in body["items"]] == [None, "closed", "rejected"]
    assert body["items"][2] == {
        "id": first,
        "created_at": "2031-04-20T15:00:00Z",
        "action": "pro_profile.set_verification",
        "kind": "pros",
        "status": "rejected",
        "entity_type": "pro_profile",
        "entity_id": str(world.pro.profile_id),
        "reason": reason,
        "subject": {
            **NOTHING,
            "pro": {"id": str(world.pro.profile_id), "name": "María P.", "deleted": False},
        },
    }


async def test_rows_of_one_instant_are_neither_skipped_nor_repeated(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Rows recorded by hand in one transaction share its time, to the microsecond: the id places
    them."""
    agent, path = world.agent, activity(world.agent.id)
    older = await wrote(db_session, agent, CLAIM, at=NOON)
    instant = NOON + timedelta(microseconds=512_345)
    tied = [await wrote(db_session, agent, CLAIM, at=instant) for _ in range(6)]
    newer = await wrote(db_session, agent, CLAIM, at=NOON + SECOND)
    expected = [newer, *sorted(tied, reverse=True), older]

    first = await read(db_client, world.admin, path, limit=3)
    # A row written between two pages moves none of the rest.
    await wrote(db_session, agent, CLAIM, at=NOON + HOUR)
    rest = await read_all(db_client, world.admin, path, first["next_cursor"], limit=3)

    assert ids(first["items"] + rest) == expected


async def test_a_page_has_the_settings_sizes_and_the_last_one_no_cursor(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    path = activity(world.agent.id)
    for second in range(MOST + 1):
        await wrote(db_session, world.agent, CLAIM, at=NOON + second * SECOND)

    default = await read(db_client, world.admin, path)
    capped = await read(db_client, world.admin, path, limit=1_000)
    exact = await read(
        db_client, world.admin, path, cursor=default["next_cursor"], limit=MOST + 1 - PAGE
    )

    assert (len(default["items"]), len(capped["items"])) == (PAGE, MOST)
    assert capped["next_cursor"] is not None
    # Exactly the rows that are left: there is no next page to ask for.
    assert (len(exact["items"]), exact["next_cursor"]) == (MOST + 1 - PAGE, None)


@pytest.mark.parametrize(
    "query",
    [
        {"cursor": "!!"},
        {"cursor": "bm90LWEtY3Vyc29y"},
        {"cursor": "x" * 201},
        {"cursor": cursor(f"2031-04-20T17:00:00|{uuid.uuid4()}")},
        {"cursor": cursor(f"0001-01-01T00:00:00+14:00|{uuid.uuid4()}")},
        {"cursor": cursor("2031-04-20T17:00:00+00:00|7")},
        {"limit": "0"},
        {"kind": "money"},
        {"from": "20/04/2031"},
        {"to": "2031-02-30"},
    ],
    ids=lambda query: next(iter(query.items()))[1][:30],
)
async def test_what_the_list_cannot_read_is_a_422(
    db_client: httpx.AsyncClient, world: JobWorld, query: dict[str, str]
) -> None:
    response = await db_client.get(
        activity(world.agent.id), params=query, headers=world.admin.headers
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert response.headers["cache-control"] == "no-store"


# --- The kinds ---


async def test_each_kind_lists_its_own_actions_and_the_summary_counts_the_same(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """The chat's messages apart, on both sides, until they are asked for."""
    path = activity(world.agent.id)
    every = {action for actions in KINDS.values() for action in actions} | NO_KIND
    for action in every:
        await wrote(db_session, world.agent, action)
        await wrote(db_session, world.admin, action)  # never counted, never listed
    await wrote(db_session, world.agent, MESSAGE)

    async def listed(**query: Any) -> list[str]:
        items = await read_all(db_client, world.admin, path, limit=MOST, **query)
        if "kind" in query:
            assert {item["kind"] for item in items} == {query["kind"]}
        return sorted(item["action"] for item in items)

    for kind, actions in KINDS.items():
        assert await listed(kind=kind) == sorted(actions - {MESSAGE})
    assert await listed() == sorted(every - {MESSAGE})
    everything = sorted([*every, MESSAGE])
    assert await listed(include_chat_messages=True) == everything
    assert await listed(kind="support", include_chat_messages=True) == sorted(
        [*KINDS["support"], MESSAGE]
    )
    assert await read(db_client, world.admin, summary(world.agent.id)) == {
        "counts": {kind: len(actions - {MESSAGE}) for kind, actions in KINDS.items()},
        "chat_messages": 2,
        "refunded_cents": 0,
        "released_cents": 0,
    }


# --- The days ---


async def test_the_days_are_whole_and_the_business_time_zones(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """The clocks go forward on 9 March 2031: in Chicago that day is 06:00Z to 05:00Z."""
    agent, admin = world.agent, world.admin
    start = datetime(2031, 3, 9, 6, tzinfo=UTC)
    end = datetime(2031, 3, 10, 5, tzinfo=UTC)
    before, opens, closes, after = [
        await wrote(db_session, agent, CLAIM, at=at)
        for at in (start - SECOND, start, end - SECOND, end)
    ]
    for query, expected in (
        ({"from": "2031-03-09", "to": "2031-03-09"}, [closes, opens]),
        ({"from": "2031-03-09"}, [after, closes, opens]),
        ({"to": "2031-03-09"}, [closes, opens, before]),
        ({"from": "0001-01-01", "to": "9999-12-31"}, [after, closes, opens, before]),
        ({"from": "2031-03-11"}, []),
    ):
        listed = await read(db_client, admin, activity(agent.id), **query)
        counted = await read(db_client, admin, summary(agent.id), **query)
        assert ids(listed["items"]) == expected, query
        assert counted["counts"]["requests"] == len(expected), query


async def test_a_range_that_ends_before_it_starts_is_a_422(
    db_client: httpx.AsyncClient, world: JobWorld
) -> None:
    for path in (activity(world.agent.id), summary(world.agent.id)):
        for query, code in (
            ({"from": "2031-04-21", "to": "2031-04-20"}, "invalid_range"),
            ({"from": "yesterday"}, "validation_error"),
        ):
            response = await db_client.get(path, params=query, headers=world.admin.headers)
            assert (response.status_code, response.json()["error"]["code"]) == (422, code)


# --- What a row is about ---


async def one_of_each(session: AsyncSession, world: JobWorld, actor: Party) -> dict[str, Any]:
    """A row about each kind of thing, with a phone and an email in its reason: the facts it
    should show, by the row's id."""
    job = await make_job(session, world, JobStatus.COMPLETED)
    split = await make_job(session, world, JobStatus.DISPUTED)
    waiting = await make_job(session, world, JobStatus.DISPUTED)
    asked_about = await make_job(session, world, JobStatus.COMPLETED)
    decided = await add_dispute(session, split, by=world.admin, refund=4_000, release=8_000)
    undecided = await add_dispute(session, waiting)
    about_a_job = await add_ticket(session, TicketTopic.PAYMENT, job=asked_about)
    a_visitors = await add_ticket(session, TicketTopic.ACCOUNT)
    chat = await add_chat(session, world.pro)

    async def request_of(request_id: uuid.UUID) -> dict[str, str]:
        return {"id": str(request_id), "code": await code_of(session, request_id)}

    request = await request_of(job.request_id)
    pro_id = world.pro.profile_id
    pro = {"id": str(pro_id), "name": "María P.", "deleted": False}
    action, thing = AuditAction, AuditEntityType
    rows: list[tuple[AuditAction, AuditEntityType, uuid.UUID, uuid.UUID | None, dict[str, Any]]] = [
        (action.PRO_PROFILE_SET_VERIFICATION, thing.PRO_PROFILE, pro_id, None, {"pro": pro}),
        # The document itself may be gone: its row names the pro.
        (action.PRO_DOCUMENT_REVIEW, thing.PRO_DOCUMENT, uuid.uuid4(), pro_id, {"pro": pro}),
        (CLAIM, thing.SERVICE_REQUEST, job.request_id, None, {"request": request}),
        (
            action.REQUEST_ASSIGN_PRO,
            thing.SERVICE_REQUEST,
            job.request_id,
            pro_id,
            {"request": request, "pro": pro},
        ),
        (action.JOB_TRANSFER_READ, thing.JOB, job.id, None, {"request": request}),
        (
            action.DISPUTE_RESOLVE,
            thing.DISPUTE,
            decided,
            None,
            {
                "request": await request_of(split.request_id),
                "dispute": {
                    "status": "resolved",
                    "resolution": "partial_release",
                    "customer_refund_cents": 4_000,
                    "pro_release_cents": 8_000,
                },
            },
        ),
        (
            action.DISPUTE_READ,
            thing.DISPUTE,
            undecided,
            None,
            {
                "request": await request_of(waiting.request_id),
                "dispute": {
                    "status": "open",
                    "resolution": None,
                    "customer_refund_cents": None,
                    "pro_release_cents": None,
                },
            },
        ),
        (
            action.SUPPORT_TICKET_REPLY,
            thing.SUPPORT_TICKET,
            about_a_job,
            None,
            {"request": await request_of(asked_about.request_id), "ticket_topic": "payment"},
        ),
        (
            action.SUPPORT_TICKET_REPLY,
            thing.SUPPORT_TICKET,
            a_visitors,
            None,
            {"ticket_topic": "account"},
        ),
        (
            action.SUPPORT_CHAT_ACCEPT,
            thing.SUPPORT_CHAT,
            chat,
            None,
            {
                "account": {
                    "id": str(world.pro.id),
                    "name": "María P.",
                    "role": "pro",
                    "deleted": False,
                }
            },
        ),
        (
            action.STAFF_REACTIVATE,
            thing.USER,
            world.agent.id,
            None,
            {
                "account": {
                    "id": str(world.agent.id),
                    "name": AGENT_NAME,
                    "role": "agent",
                    "deleted": False,
                }
            },
        ),
        (action.PAYMENT_INTENT_ADOPT, thing.PAYMENT, uuid.uuid4(), None, {}),
        (action.TIP_INTENT_ALLOW_NEW, thing.TIP, uuid.uuid4(), None, {}),
    ]
    return {
        await wrote(
            session,
            actor,
            name,
            entity_type,
            entity_id,
            after=None if named is None else {"pro_id": str(named)},
            reason=RESOLUTION_NOTE,
        ): {**NOTHING, **facts}
        for name, entity_type, entity_id, named, facts in rows
    }


@pytest.mark.parametrize("name", ["activity", "search"])
async def test_each_row_names_what_it_is_about_and_nothing_private(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, name: str
) -> None:
    """On three pages, since each page is masked by itself."""
    expected = await one_of_each(db_session, world, world.agent)

    path = the_list(name, world.agent.id)
    items = await read_all(db_client, world.admin, path, limit=5)

    assert {item["id"]: item["subject"] for item in items} == expected
    assert {item["reason"] for item in items} == {NOTE_SHOWN}
    for private in PRIVATE:
        assert private not in str(items)


async def test_a_status_is_answered_only_when_the_action_set_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Every action, with a status in its row: a request's card read while a pro is sought, or a
    job's transfer that failed, would read as "moved it to finding_pro" and "the job failed"."""
    every = {action for actions in KINDS.values() for action in actions} | NO_KIND
    for action in every:
        await wrote(db_session, world.agent, action, after={"status": "zq"})

    items = await read_all(
        db_client, world.admin, activity(world.agent.id), limit=MOST, include_chat_messages=True
    )

    assert {item["action"] for item in items} == every
    assert {item["action"] for item in items if item["status"] == "zq"} == SETS_STATUS
    assert {item["status"] for item in items if item["action"] not in SETS_STATUS} == {None}


@pytest.mark.parametrize("name", ["activity", "search"])
@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        pytest.param(f"Called {NOTE_PHONE}: agreed.", "Called •••: agreed.", id="a phone"),
        pytest.param(f"Wrote to {NOTE_EMAIL}: agreed.", "Wrote to •••: agreed.", id="an email"),
        pytest.param(NOTE_EMAIL, "•••", id="nothing but a contact"),
        pytest.param(LONG_NOTE + NOTE_PHONE, LONG_NOTE + "•••", id="the end of a long note"),
        # A rejection (a pro's, a document's) and a fee override are masked before they are stored.
        pytest.param("Write to •••.", "Write to •••.", id="stored masked"),
        pytest.param(
            "JF-000124: $214.00 back, ZIP 33139, agreed 04/20 at 10:30.",
            "JF-000124: $214.00 back, ZIP 33139, agreed 04/20 at 10:30.",
            id="no contact",
        ),
    ],
)
async def test_a_reason_is_shown_without_contacts_and_kept_as_typed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    typed: str,
    shown: str,
    name: str,
) -> None:
    """Staff's own words: here, a dispute's note. Masked as they are read, with or without
    filters, so the rows already in the log are covered and none is rewritten."""
    job = await make_job(db_session, world, JobStatus.DISPUTED)
    dispute = await add_dispute(db_session, job, by=world.admin, refund=4_000, release=8_000)
    await wrote(
        db_session,
        world.admin,
        AuditAction.DISPUTE_RESOLVE,
        AuditEntityType.DISPUTE,
        dispute,
        reason=typed,
    )

    day = {"from": "2031-04-20", "to": "2031-04-20"}
    every_filter: dict[str, dict[str, str]] = {
        "activity": {"kind": "disputes"},
        "search": {
            "action": AuditAction.DISPUTE_RESOLVE,
            "actor_id": str(world.admin.id),
            "entity_type": AuditEntityType.DISPUTE,
            "entity_id": str(dispute),
        },
    }
    path = the_list(name, world.admin.id)
    unfiltered = await read(db_client, world.admin, path)
    filtered = await read(db_client, world.admin, path, **every_filter[name], **day)

    assert filtered == unfiltered
    (item,) = filtered["items"]
    assert item["reason"] == shown
    assert item["subject"] == {
        **NOTHING,
        "request": {
            "id": str(job.request_id),
            "code": await code_of(db_session, job.request_id),
        },
        "dispute": {
            "status": "resolved",
            "resolution": "partial_release",
            "customer_refund_cents": 4_000,
            "pro_release_cents": 8_000,
        },
    }
    assert [row.reason for row in await audit_rows(db_session)] == [typed]


@pytest.mark.parametrize("name", ["activity", "search"])
@pytest.mark.usefixtures("readings")
async def test_a_reason_already_in_the_log_is_read_with_its_contacts_masked(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, name: str
) -> None:
    """A row from before #984 holds its reason as typed. Its read has the guarantee that the text
    stored since then has (#1014), and the row is not rewritten."""
    typed = "zq1014 Ana wrote from ana@example.com and called from 305-555-0142"
    await wrote(db_session, world.admin, AuditAction.DISPUTE_RESOLVE, reason=typed)

    (item,) = (await read(db_client, world.admin, the_list(name, world.admin.id)))["items"]

    assert item["reason"] == "zq1014 Ana wrote from ••• and called from •••"
    assert [row.reason for row in await audit_rows(db_session)] == [typed]


@pytest.mark.parametrize("name", ["activity", "search"])
async def test_a_name_that_is_its_accounts_contact_is_withheld(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, name: str
) -> None:
    """The other text people type that the lists show: a pro's name, a staff member's, the actor's.
    No pattern sees these, only each account's own email: an admin is no exception."""
    handles = {world.agent.id: "eva.arroyo", world.pro.id: "maria.perez"}
    for person_id, handle in handles.items():
        await db_session.execute(
            update(User)
            .where(User.id == person_id)
            .values(first_name=handle, last_name="Arroyo", email=f"{handle}@leak.example")
        )
    chat = await add_chat(db_session, world.pro)
    for action, thing, thing_id in (
        (
            AuditAction.PRO_PROFILE_SET_VERIFICATION,
            AuditEntityType.PRO_PROFILE,
            world.pro.profile_id,
        ),
        (AuditAction.SUPPORT_CHAT_ACCEPT, AuditEntityType.SUPPORT_CHAT, chat),
        (AuditAction.STAFF_REACTIVATE, AuditEntityType.USER, world.agent.id),
    ):
        await wrote(db_session, world.agent, action, thing, thing_id)

    response = await db_client.get(the_list(name, world.agent.id), headers=world.admin.headers)

    named = [
        person
        for item in response.json()["items"]
        for person in (item["subject"]["pro"], item["subject"]["account"], item.get("actor"))
        if person is not None
    ]
    assert [person["name"] for person in named] == [None] * (6 if name == "search" else 3)
    for handle in handles.values():
        assert handle not in response.text


async def test_the_reasons_of_a_page_are_masked_off_the_event_loop(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As the opportunities and the quotes (#528): in a worker thread, so a page of long notes
    never holds the event loop (the thread the test, and so the app, runs on)."""
    for _ in range(2):
        await wrote(db_session, world.agent, CLAIM, reason=RESOLUTION_NOTE)
    await wrote(db_session, world.agent, CLAIM)
    threads: list[int] = []

    def recording(text: str) -> RedactionResult:
        threads.append(threading.get_ident())
        return redact_contacts(text)

    monkeypatch.setattr(audit_service, "redact_contacts", recording)
    page = (await read(db_client, world.admin, activity(world.agent.id)))["items"]

    assert sorted(str(item["reason"]) for item in page) == ["None", NOTE_SHOWN, NOTE_SHOWN]
    assert len(threads) == 2  # one for each reason, none for the row that has none
    assert threading.get_ident() not in threads


async def test_a_deleted_pro_has_no_name_and_says_so(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await add_chat(db_session, world.pro)
    about_the_chat = await wrote(
        db_session, world.agent, AuditAction.SUPPORT_CHAT_CLOSE, AuditEntityType.SUPPORT_CHAT, chat
    )
    about_the_profile = await wrote(
        db_session,
        world.agent,
        AuditAction.PRO_REVIEW_READ,
        AuditEntityType.PRO_PROFILE,
        world.pro.profile_id,
    )
    await db_session.execute(
        update(User)
        .where(User.id == world.pro.id)
        .values(status=UserStatus.DELETED, deleted_at=NOON)
    )

    items = (await read(db_client, world.admin, activity(world.agent.id)))["items"]

    subjects = {item["id"]: item["subject"] for item in items}
    assert subjects[about_the_chat]["account"] == {
        "id": str(world.pro.id),
        "name": None,
        "role": "pro",
        "deleted": True,
    }
    assert subjects[about_the_profile]["pro"] == {
        "id": str(world.pro.profile_id),
        "name": None,
        "deleted": True,
    }


async def test_a_row_about_nothing_that_exists_is_listed_all_the_same(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """`entity_id` has no foreign key and nothing enforces what `after` holds, and a row can
    never be corrected: one must not take down the page it is on."""
    rows = [
        await wrote(db_session, world.agent, CLAIM, entity_type) for entity_type in AuditEntityType
    ]
    rows.append(
        await wrote(
            db_session,
            world.agent,
            AuditAction.PRO_DOCUMENT_REVIEW,
            AuditEntityType.PRO_DOCUMENT,
            after={"pro_id": "not-an-id", "status": 7},
        )
    )

    items = await read_all(db_client, world.admin, activity(world.agent.id))

    assert set(ids(items)) == set(rows)
    assert all(item["subject"] == NOTHING for item in items)


# --- The money ---


async def test_the_summary_adds_up_the_disputes_they_resolved_on_those_days(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    admin, agent = world.admin, world.agent
    start = datetime(2031, 3, 9, 6, tzinfo=UTC)  # 9 March in Chicago
    end = datetime(2031, 3, 10, 5, tzinfo=UTC)
    released, refunded = DisputeResolution.RELEASED, DisputeResolution.REFUNDED
    for by, resolution, refund, release, at in (
        (admin, DisputeResolution.PARTIAL_RELEASE, 4_000, 8_000, start),
        (admin, refunded, 21_400, 0, end - SECOND),
        (admin, released, 0, 100, start - SECOND),  # the day before
        (admin, released, 0, 10, end),  # the day after
        (agent, refunded, 1, 1, start),  # someone else's decision
    ):
        job = await make_job(db_session, world, JobStatus.DISPUTED)
        await add_dispute(
            db_session, job, by=by, resolution=resolution, refund=refund, release=release, at=at
        )
    await add_dispute(db_session, await make_job(db_session, world, JobStatus.DISPUTED))

    async def cents(**query: str) -> tuple[int, int]:
        body = await read(db_client, admin, summary(admin.id), **query)
        return body["refunded_cents"], body["released_cents"]

    assert await cents(**{"from": "2031-03-09", "to": "2031-03-09"}) == (25_400, 8_000)
    assert await cents() == (25_400, 8_110)
    assert await cents(**{"to": "2031-03-08"}) == (0, 100)


# --- What a read leaves behind, and what it costs ---


async def test_a_read_writes_nothing_and_logs_who_read_what(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reads of the log are not audited: Postgres itself refuses a write here (SQLSTATE 25006),
    and the reads still answer."""
    await one_of_each(db_session, world, world.agent)
    before = await audit_rows(db_session)
    bind = db_session.bind
    assert isinstance(bind, AsyncConnection)
    await bind.execute(text("SET TRANSACTION READ ONLY"))

    with caplog.at_level(logging.INFO):
        await read(db_client, world.admin, activity(world.agent.id), kind="pros")
        await read(db_client, world.admin, summary(world.agent.id), **{"from": "2031-04-20"})

    assert await audit_rows(db_session) == before
    about = {"admin_id": str(world.admin.id), "user_id": str(world.agent.id)}
    assert read_lines(caplog) == [
        {**about, "read": "activity", "kind": "pros", "include_chat_messages": False, "rows": 2},
        {**about, "read": "summary", "first_day": "2031-04-20"},
    ]
    for private in (*PRIVATE, "María"):
        assert private not in caplog.text


async def test_a_page_costs_the_same_whatever_it_holds(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    connection = await db_session.connection()
    statements: list[str] = []

    def record(*args: Any) -> None:
        if not args[2].lstrip().upper().startswith(("SAVEPOINT", "RELEASE", "ROLLBACK")):
            statements.append(args[2])

    async def cost(rows: int) -> int:
        db_session.expunge_all()  # as a request that starts with nothing read
        statements.clear()
        event.listen(connection.sync_connection, "before_cursor_execute", record)
        try:
            body = await read(db_client, world.admin, activity(world.agent.id), limit=MOST)
        finally:
            event.remove(connection.sync_connection, "before_cursor_execute", record)
        assert len(body["items"]) == rows
        return len(statements)

    # The reader, the staff member and the rows; then what the rows are about, in eight.
    assert await cost(0) == 3, statements
    each = len(await one_of_each(db_session, world, world.agent))
    assert await cost(each) == 11, statements
    # As many again, about other things: another pro's, since a pro has one open chat.
    await one_of_each(db_session, replace(world, pro=world.other_pro), world.agent)
    assert await cost(2 * each) == 11, statements


def test_the_routes_are_published_with_their_errors(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    listed = paths["/v1/admin/agents/{user_id}/activity"]["get"]
    counted = paths["/v1/admin/agents/{user_id}/summary"]["get"]

    for operation in (listed, counted):
        assert set(operation["responses"]) >= {"200", "401", "403", "404", "422"}
    assert {parameter["name"] for parameter in listed["parameters"]} == {
        "user_id",
        "kind",
        "from",
        "to",
        "include_chat_messages",
        "limit",
        "cursor",
    }
    assert {parameter["name"] for parameter in counted["parameters"]} == {"user_id", "from", "to"}
