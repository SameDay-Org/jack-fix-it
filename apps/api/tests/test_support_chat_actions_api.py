"""The live support chat, what the team does with a conversation (#736): accept a requested one
with the first message (POST /v1/admin/support/chats/{id}/accept), write in it (POST
.../messages), close it (POST .../close) and hand it over (PATCH .../assignee, admins only),
each audited; and an admin's badge for the open conversations whose assignee cannot attend
them (the Vault's N1 on #838; #724). Races on real commits: test_support_chat_action_races."""

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Final

import httpx
import pytest
import sentry_sdk
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ForbiddenError
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.audit.types import ActorNotStaffError
from app.modules.staff.types import ALL_PERMISSIONS, Permission
from app.modules.support_chat.actions import SupportChatActionService
from app.modules.support_chat.errors import (
    InvalidSupportChatInputError,
    SupportChatNotAssigneeError,
)
from app.modules.support_chat.models import SupportChat, SupportChatMessage
from app.modules.support_chat.schemas import SupportChatMessageIn
from app.modules.users.models import User
from app.modules.users.types import UserRole, UserStatus
from app.observability import JsonFormatter
from app.rate_limit import get_rate_limiter
from tests.conftest import InMemoryRateLimiter, make_settings, quiet_support_chat_notifier
from tests.job_world import JobWorld, Party, _user
from tests.staff_helpers import grant, revoke_all
from tests.test_chat_originals import _app, _client
from tests.test_quote_list_api import counted_statements
from tests.test_sentry_scrubbing import TEST_DSN, MemoryTransport, _payloads, sentry_transport
from tests.test_staff_deactivation_api import deactivate
from tests.test_staff_permissions_api import put as set_permission
from tests.test_support_chat_api import (
    BODY,
    CLOSED,
    FORBIDDEN,
    NOW,
    OPEN,
    PHONE,
    RATE_LIMITED,
    REQUESTED,
    SENTINEL,
    TEXT_LEAKS,
    VALIDATION_ERROR,
    account_of,
)
from tests.test_support_chat_inbox_api import (
    BASE,
    ITEM_KEYS,
    MESSAGE_KEYS,
    NOT_FOUND,
    Team,
    chat_of,
    clock,
    pros,
    read_up_to,
    summary,
    team,
    when,
    world,
    write,
)
from tests.test_support_chat_thread_api import CHAT_CLOSED, NOT_ACCEPTED

__all__ = ["sentry_transport", "team", "world"]  # fixtures, used by name

PRO_BASE: Final = "/v1/support/chats"
REPLY: Final = f"Looking into it now {SENTINEL}, or call {PHONE}"
ALREADY_ACCEPTED = {
    "error": {
        "code": "support_chat_already_accepted",
        "message": "Someone on the team already accepted this conversation.",
    }
}
NOT_ASSIGNEE = {
    "error": {
        "code": "support_chat_not_assignee",
        "message": "This conversation is assigned to someone else on the team.",
    }
}
INVALID_ASSIGNEE = {
    "error": {
        "code": "invalid_assignee",
        "message": "The conversation can only go to an active agent or admin.",
    }
}
LACKS_PERMISSION = {
    "error": {
        "code": "assignee_lacks_permission",
        "message": "That agent does not have the permission this needs.",
    }
}
INVALID_TOKEN = "invalid_token"
ROUTES = ("accept", "send", "close", "reassign")
LEAKS = (*TEXT_LEAKS, REPLY, "Lucía", "Tomás", "Rosa")


async def act(
    client: httpx.AsyncClient,
    route: str,
    headers: dict[str, str],
    chat_id: uuid.UUID,
    *,
    agent_id: uuid.UUID | None = None,
    body: str = REPLY,
) -> httpx.Response:
    """One of the four actions, as `headers` asks it."""
    if route == "accept":
        return await client.post(f"{BASE}/{chat_id}/accept", json={"body": body}, headers=headers)
    if route == "send":
        return await client.post(f"{BASE}/{chat_id}/messages", json={"body": body}, headers=headers)
    if route == "close":
        return await client.post(f"{BASE}/{chat_id}/close", headers=headers)
    assert route == "reassign"
    target = agent_id if agent_id is not None else uuid.uuid4()
    return await client.patch(
        f"{BASE}/{chat_id}/assignee", json={"agent_id": str(target)}, headers=headers
    )


async def accept(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, body: str = REPLY
) -> httpx.Response:
    return await act(client, "accept", party.headers, chat_id, body=body)


async def send(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, body: str = REPLY
) -> httpx.Response:
    return await act(client, "send", party.headers, chat_id, body=body)


async def close(client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID) -> httpx.Response:
    return await act(client, "close", party.headers, chat_id)


async def reassign(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, agent_id: uuid.UUID
) -> httpx.Response:
    return await act(client, "reassign", party.headers, chat_id, agent_id=agent_id)


async def fresh(session: AsyncSession, chat_id: uuid.UUID) -> SupportChat:
    statement = (
        select(SupportChat)
        .where(SupportChat.id == chat_id)
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(statement)).one()


async def messages_of(session: AsyncSession, chat_id: uuid.UUID) -> list[SupportChatMessage]:
    statement = (
        select(SupportChatMessage)
        .where(SupportChatMessage.chat_id == chat_id)
        .order_by(SupportChatMessage.created_at, SupportChatMessage.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def audits(session: AsyncSession, chat_id: uuid.UUID) -> list[AuditLog]:
    statement = (
        select(AuditLog)
        .where(AuditLog.entity_type == "support_chat", AuditLog.entity_id == chat_id)
        .order_by(AuditLog.created_at, AuditLog.id)
    )
    return list((await session.scalars(statement)).all())


Snapshot = tuple[tuple[object, ...], list[uuid.UUID], list[uuid.UUID]]


async def snapshot(session: AsyncSession, chat_id: uuid.UUID) -> Snapshot:
    """Everything an action could write: the chat's columns, its messages, its audit rows."""
    chat = await fresh(session, chat_id)
    return (
        (
            chat.status,
            chat.assigned_agent_id,
            chat.accepted_at,
            chat.last_message_at,
            chat.closed_at,
            chat.closed_by_id,
        ),
        [message.id for message in await messages_of(session, chat_id)],
        [row.id for row in await audits(session, chat_id)],
    )


def stamp(value: str | None) -> datetime | None:
    return None if value is None else when(value)


# --- Accept ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("who", "name"), [("lucia", "Lucía"), ("rosa", "Rosa")])
async def test_a_staff_member_accepts_a_requested_chat_with_the_first_message(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, who: str, name: str
) -> None:
    """An agent with support_chat may accept, an admin too: the chat is open, assigned to the
    caller, with the first message, accepted_at and last_message_at at one clock read; one
    audit row."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))
    staff: Party = getattr(team, who)

    response = await accept(db_client, staff, chat.id, f"  {REPLY}\n")

    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    answer = response.json()
    assert (set(answer), set(answer["chat"]), set(answer["message"])) == (
        {"chat", "message"},
        ITEM_KEYS,
        MESSAGE_KEYS,
    )
    row = await fresh(db_session, chat.id)
    [message] = await messages_of(db_session, chat.id)
    assert (row.status, row.assigned_agent_id) == (OPEN, staff.id)
    assert row.accepted_at == row.last_message_at == message.created_at
    assert message.created_at > chat.created_at
    assert (message.sender_id, message.from_staff, message.body) == (staff.id, True, REPLY)
    assert answer["message"] == {
        "id": str(message.id),
        "sender": "staff",
        "staff_first_name": name,
        "body": REPLY,
        "created_at": answer["message"]["created_at"],
    }
    assert when(answer["message"]["created_at"]) == message.created_at
    item = answer["chat"]
    assert (item["id"], item["status"], item["assignee_id"], item["assignee_first_name"]) == (
        str(chat.id),
        "open",
        str(staff.id),
        name,
    )
    assert stamp(item["accepted_at"]) == stamp(item["last_message_at"]) == message.created_at
    assert (item["closed_at"], item["closed_by_id"], item["unread_count"]) == (None, None, 0)
    [audit] = await audits(db_session, chat.id)
    assert (audit.actor_user_id, audit.action, audit.before, audit.after, audit.reason) == (
        staff.id,
        "support_chat.accept",
        {"status": "requested"},
        {"status": "open", "assigned_agent_id": str(staff.id), "message_id": str(message.id)},
        None,
    )
    # The pro sees the team's answer, unread.
    listed = await db_client.get(PRO_BASE, headers=pro.headers)
    assert [(i["status"], i["unread_count"]) for i in listed.json()["items"]] == [("open", 1)]


async def test_the_longest_first_message_is_accepted(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))

    response = await accept(db_client, team.lucia, chat.id, "x" * 2000)

    assert response.status_code == 200, response.text
    assert [m.body for m in await messages_of(db_session, chat.id)] == ["x" * 2000]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"body": ""},
        {"body": " \n\t "},
        {"body": "x" * 2001},
        {"body": "a\x00b"},
        {"body": BODY, "assigned_agent_id": str(uuid.uuid4())},
        {"body": 7},
    ],
    ids=["no-body", "no-field", "empty", "blank", "too-long", "nul", "extra-field", "number"],
)
async def test_an_accept_without_a_valid_first_message_is_422_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, payload: object
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))
    before = await snapshot(db_session, chat.id)

    response = await db_client.post(
        f"{BASE}/{chat.id}/accept", json=payload, headers=team.lucia.headers
    )

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await snapshot(db_session, chat.id) == before


async def test_an_accepted_chat_is_not_accepted_again(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """The first accept won: another agent, an admin and the assignee themself get the 409."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.tomas)
    before = await snapshot(db_session, chat.id)

    for staff in (team.lucia, team.rosa, team.tomas):
        response = await accept(db_client, staff, chat.id)
        assert (response.status_code, response.json()) == (409, ALREADY_ACCEPTED)

    assert await snapshot(db_session, chat.id) == before


@pytest.mark.parametrize("closer", ["staff", "deletion"])
async def test_a_closed_chat_is_not_accepted(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, closer: str
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = (
        await chat_of(
            db_session, pro, CLOSED, at=at(0), agent=team.tomas, closed=at(5), closer=team.rosa
        )
        if closer == "staff"
        else await chat_of(db_session, pro, CLOSED, at=at(0), closed=at(5))
    )
    before = await snapshot(db_session, chat.id)

    response = await accept(db_client, team.lucia, chat.id)

    assert (response.status_code, response.json()) == (409, CHAT_CLOSED)
    assert await snapshot(db_session, chat.id) == before


@pytest.mark.parametrize("body", ["", " \n "], ids=["empty", "blank"])
async def test_a_body_the_database_refuses_is_a_422_not_a_500(
    db_session: AsyncSession, team: Team, body: str
) -> None:
    """The schema trims and bounds a body first. Should one it lets through still be blank to
    Postgres, the CHECK's refusal is the same validation error, nothing of the action is
    written, and the request's transaction goes on."""
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    waiting = await chat_of(db_session, first, REQUESTED, at=at(0))
    opened = await chat_of(db_session, second, OPEN, at=at(0), agent=team.lucia)
    service = SupportChatActionService(db_session, quiet_support_chat_notifier())
    lucia = await account_of(db_session, team.lucia)
    before = [await snapshot(db_session, chat.id) for chat in (waiting, opened)]

    with pytest.raises(InvalidSupportChatInputError):
        await service.accept(lucia, waiting.id, SupportChatMessageIn.model_construct(body=body))
    with pytest.raises(InvalidSupportChatInputError):
        await service.send(lucia, opened.id, SupportChatMessageIn.model_construct(body=body))

    assert [await snapshot(db_session, chat.id) for chat in (waiting, opened)] == before
    accepted = await service.accept(lucia, waiting.id, SupportChatMessageIn(body=REPLY))
    sent = await service.send(lucia, opened.id, SupportChatMessageIn(body=REPLY))
    assert (accepted.chat.status, accepted.message.body, sent.body) == (OPEN, REPLY, REPLY)


# --- Write ----------------------------------------------------------------------------------


async def test_the_assignee_writes_in_their_open_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    await write(db_session, chat, pro, 1, team=False)

    response = await send(db_client, team.lucia, chat.id, f"\n {REPLY} ")

    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    row = await fresh(db_session, chat.id)
    _, message = await messages_of(db_session, chat.id)
    assert response.json() == {
        "id": str(message.id),
        "sender": "staff",
        "staff_first_name": "Lucía",
        "body": REPLY,
        "created_at": response.json()["created_at"],
    }
    assert when(response.json()["created_at"]) == message.created_at == row.last_message_at
    assert (message.sender_id, message.from_staff) == (team.lucia.id, True)
    assert (row.status, row.assigned_agent_id, row.accepted_at) == (OPEN, team.lucia.id, at(0))
    [audit] = await audits(db_session, chat.id)
    assert (audit.actor_user_id, audit.action, audit.before, audit.after) == (
        team.lucia.id,
        "support_chat.message_sent",
        {},
        {"message_id": str(message.id)},
    )


async def test_only_the_assignee_writes_an_admin_unassigned_reads_only(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    before = await snapshot(db_session, chat.id)

    for staff in (team.tomas, team.rosa):
        response = await send(db_client, staff, chat.id)
        assert (response.status_code, response.json()) == (403, NOT_ASSIGNEE)

    assert await snapshot(db_session, chat.id) == before


async def test_nobody_writes_before_the_accept_or_after_the_close(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    waiting = await chat_of(db_session, first, REQUESTED, at=at(0))
    closed = await chat_of(
        db_session, second, CLOSED, at=at(0), agent=team.lucia, closed=at(5), closer=team.lucia
    )
    before = [await snapshot(db_session, chat.id) for chat in (waiting, closed)]

    for staff in (team.lucia, team.rosa):
        early = await send(db_client, staff, waiting.id)
        late = await send(db_client, staff, closed.id)
        assert (early.status_code, early.json()) == (409, NOT_ACCEPTED)
        assert (late.status_code, late.json()) == (409, CHAT_CLOSED)

    assert [await snapshot(db_session, chat.id) for chat in (waiting, closed)] == before


async def test_staff_messages_are_limited_per_staff_member_per_chat(
    db_session: AsyncSession, team: Team
) -> None:
    """SUPPORT_CHAT_STAFF_MESSAGE_RATE_LIMIT per staff member per chat: a refused attempt
    counts, another chat and another staff member have their own count, and the pro's limit
    is apart."""
    at = await clock(db_session)
    first, second, third = await pros(db_session, 3)
    chat = await chat_of(db_session, first, OPEN, at=at(0), agent=team.lucia)
    other = await chat_of(db_session, second, OPEN, at=at(0), agent=team.lucia)
    closed = await chat_of(
        db_session, third, CLOSED, at=at(0), agent=team.lucia, closed=at(5), closer=team.lucia
    )
    app = _app(
        make_settings(support_chat_staff_message_rate_limit=2, support_chat_message_rate_limit=5),
        db_session,
    )
    limiter = InMemoryRateLimiter(lambda: NOW)
    app.dependency_overrides[get_rate_limiter] = lambda: limiter

    async with _client(app) as client:
        allowed = [await send(client, team.lucia, chat.id) for _ in range(2)]
        over = await send(client, team.lucia, chat.id)
        elsewhere = await send(client, team.lucia, other.id)
        not_theirs = await send(client, team.tomas, chat.id)
        pro = await client.post(
            f"{PRO_BASE}/{chat.id}/messages", json={"body": BODY}, headers=first.headers
        )
        refused = [await send(client, team.lucia, closed.id) for _ in range(3)]

    assert [r.status_code for r in allowed] == [201, 201]
    assert (over.status_code, over.json()) == (429, RATE_LIMITED)
    assert 0 < int(over.headers["Retry-After"]) <= 60
    assert elsewhere.status_code == 201
    assert (not_theirs.status_code, not_theirs.json()) == (403, NOT_ASSIGNEE)
    assert pro.status_code == 201
    assert [r.status_code for r in refused] == [409, 409, 429]
    assert len(await messages_of(db_session, chat.id)) == 3


def test_the_staff_limit_is_a_setting_with_its_documented_default() -> None:
    settings = make_settings()

    assert (
        settings.support_chat_staff_message_rate_limit,
        settings.support_chat_staff_message_rate_window_seconds,
    ) == (30, 60)
    example = (Path(__file__).parents[1] / ".env.example").read_text(encoding="utf-8")
    assert "\nSUPPORT_CHAT_STAFF_MESSAGE_RATE_LIMIT=30\n" in example
    assert "\nSUPPORT_CHAT_STAFF_MESSAGE_RATE_WINDOW_SECONDS=60\n" in example
    for name in ("rate_limit", "rate_window_seconds"):
        with pytest.raises(ValidationError):
            make_settings(**{f"support_chat_staff_message_{name}": 0})


# --- Close ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("who", "name"), [("lucia", "Lucía"), ("rosa", "Rosa")])
async def test_the_assignee_or_an_admin_closes_an_open_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, who: str, name: str
) -> None:
    """Who and when are recorded; the chat is read-only for good (the pro's send is a 409)."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia, last=at(3))
    staff: Party = getattr(team, who)

    response = await close(db_client, staff, chat.id)

    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    item = response.json()
    assert set(item) == ITEM_KEYS
    row = await fresh(db_session, chat.id)
    assert (row.status, row.closed_by_id, row.assigned_agent_id) == (
        CLOSED,
        staff.id,
        team.lucia.id,
    )
    assert row.closed_at is not None
    assert row.closed_at > at(3)
    assert (item["status"], item["closed_by_id"], item["closed_by_first_name"]) == (
        "closed",
        str(staff.id),
        name,
    )
    assert stamp(item["closed_at"]) == row.closed_at
    [audit] = await audits(db_session, chat.id)
    assert (audit.actor_user_id, audit.action, audit.before, audit.after) == (
        staff.id,
        "support_chat.close",
        {"status": "open"},
        {"status": "closed", "closed_by_id": str(staff.id)},
    )
    late = await db_client.post(
        f"{PRO_BASE}/{chat.id}/messages", json={"body": BODY}, headers=pro.headers
    )
    assert (late.status_code, late.json()) == (409, CHAT_CLOSED)


async def test_another_agent_does_not_close_the_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    before = await snapshot(db_session, chat.id)

    response = await close(db_client, team.tomas, chat.id)

    assert (response.status_code, response.json()) == (403, NOT_ASSIGNEE)
    assert await snapshot(db_session, chat.id) == before


async def test_a_requested_chat_is_accepted_before_it_is_closed(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """So the pro always gets an answer: an admin cannot close it either."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))
    before = await snapshot(db_session, chat.id)

    for staff in (team.lucia, team.rosa):
        response = await close(db_client, staff, chat.id)
        assert (response.status_code, response.json()) == (409, NOT_ACCEPTED)

    assert await snapshot(db_session, chat.id) == before


@pytest.mark.parametrize("closer", ["staff", "deletion"])
async def test_closing_a_closed_chat_answers_it_unchanged_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, closer: str
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = (
        await chat_of(
            db_session, pro, CLOSED, at=at(0), agent=team.lucia, closed=at(5), closer=team.rosa
        )
        if closer == "staff"
        else await chat_of(db_session, pro, CLOSED, at=at(0), closed=at(5))
    )
    before = await snapshot(db_session, chat.id)

    for staff in (team.lucia, team.tomas, team.rosa):
        response = await close(db_client, staff, chat.id)
        assert response.status_code == 200, response.text
        item = response.json()
        assert (item["status"], stamp(item["closed_at"])) == ("closed", at(5))
        assert item["closed_by_id"] == (str(team.rosa.id) if closer == "staff" else None)

    assert await snapshot(db_session, chat.id) == before


# --- Hand over ------------------------------------------------------------------------------


async def test_an_admin_hands_an_open_chat_to_another_staff_member(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """Only the new assignee writes from then on; accepted_at and the messages stay."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia, last=at(2))

    response = await reassign(db_client, team.rosa, chat.id, team.tomas.id)

    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    item = response.json()
    assert set(item) == ITEM_KEYS
    assert (item["status"], item["assignee_id"], item["assignee_first_name"]) == (
        "open",
        str(team.tomas.id),
        "Tomás",
    )
    row = await fresh(db_session, chat.id)
    assert (row.status, row.assigned_agent_id, row.accepted_at, row.last_message_at) == (
        OPEN,
        team.tomas.id,
        at(0),
        at(2),
    )
    [audit] = await audits(db_session, chat.id)
    assert (audit.actor_user_id, audit.action, audit.before, audit.after) == (
        team.rosa.id,
        "support_chat.reassign",
        {"assigned_agent_id": str(team.lucia.id)},
        {"assigned_agent_id": str(team.tomas.id)},
    )
    gone = await send(db_client, team.lucia, chat.id)
    assert (gone.status_code, gone.json()) == (403, NOT_ASSIGNEE)
    assert (await send(db_client, team.tomas, chat.id)).status_code == 201
    # An admin may take it themself.
    taken = await reassign(db_client, team.rosa, chat.id, team.rosa.id)
    assert (taken.status_code, taken.json()["assignee_id"]) == (200, str(team.rosa.id))
    assert (await send(db_client, team.rosa, chat.id)).status_code == 201


async def test_only_an_admin_hands_a_chat_over(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    before = await snapshot(db_session, chat.id)

    for staff, target in ((team.lucia, team.tomas), (team.tomas, team.tomas)):
        response = await reassign(db_client, staff, chat.id, target.id)
        assert (response.status_code, response.json()) == (403, FORBIDDEN)

    assert await snapshot(db_session, chat.id) == before


@pytest.mark.parametrize(
    "target",
    ["unknown", "pro", "customer", "suspended-agent", "deleted-agent", "suspended-admin"],
)
async def test_the_new_assignee_is_an_active_agent_or_admin(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    team: Team,
    world: JobWorld,
    target: str,
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    targets = {
        "unknown": uuid.uuid4(),
        "pro": world.pro.id,
        "customer": world.customer.id,
        "suspended-agent": (
            await _user(db_session, UserRole.AGENT, status=UserStatus.SUSPENDED)
        ).id,
        "deleted-agent": (
            await _user(db_session, UserRole.AGENT, status=UserStatus.DELETED, deleted_at=at(10))
        ).id,
        "suspended-admin": (
            await _user(db_session, UserRole.ADMIN, status=UserStatus.SUSPENDED)
        ).id,
    }
    before = await snapshot(db_session, chat.id)

    response = await reassign(db_client, team.rosa, chat.id, targets[target])

    assert (response.status_code, response.json()) == (422, INVALID_ASSIGNEE)
    assert await snapshot(db_session, chat.id) == before


async def test_a_chat_is_not_handed_to_an_agent_without_support_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """The routes would refuse them, so nobody would answer the pro (#909). The other six
    permissions do not make up for it, nor does being the chat's assignee already; an admin,
    who has no row, always may."""
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    chat = await chat_of(db_session, first, OPEN, at=at(0), agent=team.lucia)
    lost = await chat_of(db_session, second, OPEN, at=at(0), agent=team.tomas)
    await revoke_all(db_session, team.tomas.id)
    await grant(db_session, team.tomas.id, permissions=ALL_PERMISSIONS - {Permission.SUPPORT_CHAT})
    before = [await snapshot(db_session, chat_id) for chat_id in (chat.id, lost.id)]

    refused = [
        await reassign(db_client, team.rosa, chat_id, team.tomas.id)
        for chat_id in (chat.id, lost.id)
    ]

    for response in refused:
        assert (response.status_code, response.json()) == (422, LACKS_PERMISSION)
    assert [await snapshot(db_session, chat_id) for chat_id in (chat.id, lost.id)] == before
    to_an_admin = await reassign(db_client, team.rosa, lost.id, team.rosa.id)
    assert to_an_admin.status_code == 200, to_an_admin.text
    await grant(db_session, team.tomas.id, permissions=[Permission.SUPPORT_CHAT])
    given_back = await reassign(db_client, team.rosa, chat.id, team.tomas.id)
    assert given_back.status_code == 200, given_back.text


async def test_a_hand_over_to_the_current_assignee_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    before = await snapshot(db_session, chat.id)

    response = await reassign(db_client, team.rosa, chat.id, team.lucia.id)

    assert response.status_code == 200, response.text
    assert response.json()["assignee_id"] == str(team.lucia.id)
    assert await snapshot(db_session, chat.id) == before


async def test_only_an_open_chat_is_handed_over(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    waiting = await chat_of(db_session, first, REQUESTED, at=at(0))
    closed = await chat_of(
        db_session, second, CLOSED, at=at(0), agent=team.lucia, closed=at(5), closer=team.lucia
    )
    before = [await snapshot(db_session, chat.id) for chat in (waiting, closed)]

    early = await reassign(db_client, team.rosa, waiting.id, team.tomas.id)
    late = await reassign(db_client, team.rosa, closed.id, team.tomas.id)

    assert (early.status_code, early.json()) == (409, NOT_ACCEPTED)
    assert (late.status_code, late.json()) == (409, CHAT_CLOSED)
    assert [await snapshot(db_session, chat.id) for chat in (waiting, closed)] == before


@pytest.mark.parametrize(
    "payload",
    [None, {}, {"agent_id": "nope"}, {"agent_id": None}, {"agent_id": str(uuid.uuid4()), "x": 1}],
    ids=["no-body", "no-field", "not-a-uuid", "null", "extra-field"],
)
async def test_a_bad_hand_over_body_is_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, payload: object
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)

    response = await db_client.patch(
        f"{BASE}/{chat.id}/assignee", json=payload, headers=team.rosa.headers
    )

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


# --- Who: role and ownership ----------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
async def test_no_token_is_401(db_client: httpx.AsyncClient, route: str) -> None:
    response = await act(db_client, route, {}, uuid.uuid4())

    assert response.status_code == 401
    assert response.json()["error"]["code"] == INVALID_TOKEN


@pytest.mark.parametrize("who", ["own-pro", "other-pro", "customer"])
@pytest.mark.parametrize("route", ROUTES)
async def test_pros_and_customers_get_403_and_change_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    team: Team,
    world: JobWorld,
    route: str,
    who: str,
) -> None:
    """The team's routes take staff only: the chat's own pro is refused as any other user."""
    at = await clock(db_session)
    owner, other = await pros(db_session, 2)
    chat = (
        await chat_of(db_session, owner, REQUESTED, at=at(0))
        if route == "accept"
        else await chat_of(db_session, owner, OPEN, at=at(0), agent=team.lucia)
    )
    party = {"own-pro": owner, "other-pro": other, "customer": world.customer}[who]
    before = await snapshot(db_session, chat.id)

    response = await act(db_client, route, party.headers, chat.id, agent_id=team.tomas.id)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await snapshot(db_session, chat.id) == before


@pytest.mark.parametrize("route", ROUTES)
async def test_an_unknown_chat_is_404(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, route: str
) -> None:
    staff = team.rosa if route == "reassign" else team.lucia

    response = await act(db_client, route, staff.headers, uuid.uuid4(), agent_id=team.tomas.id)

    assert (response.status_code, response.json()) == (404, NOT_FOUND)


async def test_the_service_refuses_another_role_whatever_the_route_let_through(
    db_session: AsyncSession, team: Team, world: JobWorld
) -> None:
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    waiting = await chat_of(db_session, first, REQUESTED, at=at(0))
    opened = await chat_of(db_session, second, OPEN, at=at(0), agent=team.lucia)
    service = SupportChatActionService(db_session, quiet_support_chat_notifier())
    data = SupportChatMessageIn(body=REPLY)

    for party in (first, world.customer):
        user = await account_of(db_session, party)
        with pytest.raises(ForbiddenError):
            await service.accept(user, waiting.id, data)
        with pytest.raises(ForbiddenError):
            await service.send(user, opened.id, data)
        with pytest.raises(ForbiddenError):
            await service.close(user, opened.id)
        with pytest.raises(ForbiddenError):
            await service.reassign(user, opened.id, team.tomas.id)

    assert (await fresh(db_session, waiting.id)).status is REQUESTED
    assert (await fresh(db_session, opened.id)).status is OPEN


async def test_the_service_decides_on_the_account_as_last_committed(
    db_session: AsyncSession, team: Team
) -> None:
    """The caller's role and status are read now, never the ones a token or an earlier read
    carried: an agent suspended since is refused; an admin demoted to agent since hands
    nothing over and closes only their own chats, with support_chat and all."""
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    waiting = await chat_of(db_session, first, REQUESTED, at=at(0))
    opened = await chat_of(db_session, second, OPEN, at=at(0), agent=team.lucia)
    service = SupportChatActionService(db_session, quiet_support_chat_notifier())
    lucia = await account_of(db_session, team.lucia)
    rosa = await account_of(db_session, team.rosa)
    await db_session.execute(
        update(User).where(User.id == team.lucia.id).values(status=UserStatus.SUSPENDED)
    )
    await db_session.execute(
        update(User).where(User.id == team.rosa.id).values(role=UserRole.AGENT)
    )
    await grant(db_session, team.rosa.id)
    before = [await snapshot(db_session, chat.id) for chat in (waiting, opened)]
    data = SupportChatMessageIn(body=REPLY)

    with pytest.raises(ForbiddenError):
        await service.accept(lucia, waiting.id, data)
    with pytest.raises(ForbiddenError):
        await service.send(lucia, opened.id, data)
    with pytest.raises(ForbiddenError):
        await service.close(lucia, opened.id)
    with pytest.raises(ForbiddenError):
        await service.reassign(rosa, opened.id, team.tomas.id)
    with pytest.raises(SupportChatNotAssigneeError):
        await service.close(rosa, opened.id)

    assert [await snapshot(db_session, chat.id) for chat in (waiting, opened)] == before


@pytest.mark.parametrize("route", ROUTES)
async def test_an_audit_refusal_rolls_the_action_back(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    team: Team,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """The audit row is written in the action's transaction: when it is refused, nothing of
    the action stays. (Any other audit failure, on real commits: the races' file.)"""

    async def refuse(self: AuditService, *args: object, **kwargs: object) -> None:
        raise ActorNotStaffError

    monkeypatch.setattr(AuditService, "record_staff_action", refuse)
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    chat = (
        await chat_of(db_session, first, REQUESTED, at=at(0))
        if route == "accept"
        else await chat_of(db_session, second, OPEN, at=at(0), agent=team.lucia)
    )
    staff = team.rosa if route == "reassign" else team.lucia
    chat_id = chat.id
    # Committed: the service's rollback ends what the test wrote after its last commit.
    await db_session.commit()
    before = await snapshot(db_session, chat_id)

    response = await act(db_client, route, staff.headers, chat_id, agent_id=team.tomas.id)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    db_session.expunge_all()
    assert await snapshot(db_session, chat_id) == before


def lock_trail(statements: list[str]) -> list[str]:
    """The statements that lock, read the clock or write, in order, named."""
    trail: list[str] = []
    for statement in statements:
        text = " ".join(statement.split())
        if text.startswith("SELECT") and "FROM users" in text and text.endswith("FOR SHARE"):
            trail.append("users FOR SHARE")
        elif text.startswith("SELECT") and "FROM users" in text and "FOR KEY SHARE" in text:
            trail.append("pro FOR KEY SHARE")
        elif text.startswith("SELECT") and "FROM staff_invites" in text:
            trail.append("invites read")
        elif text.startswith("SELECT") and "FROM staff_permissions" in text:
            trail.append("permissions read")
        elif text.startswith("SELECT") and "FROM support_chats" in text:
            trail.append("chat FOR NO KEY UPDATE" if "FOR NO KEY UPDATE" in text else "chat read")
        elif "clock_timestamp()" in text:
            trail.append("clock")
        elif text.startswith(("INSERT", "UPDATE", "DELETE")):
            trail.append(" ".join(text.split()[:3]))
    return trail


async def test_every_action_locks_in_the_deletions_order_and_reads_the_clock_under_the_lock(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """The caller's users row (and a new assignee's) first, then the pro's FOR KEY SHARE, then
    the chat's FOR NO KEY UPDATE; the clock is read after the chat's lock, then the writes. The
    assignee's invites are read after their users row is share-locked: an invite's accept
    locks that row first (FOR UPDATE), so it went first and is seen, or it waits. So are the
    permissions of an agent, the caller's (which the route has read before) and the new
    assignee's (#909): a change of one locks that row first too."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))
    agent = ["permissions read", "users FOR SHARE", "permissions read"]
    locks = ["chat read", "pro FOR KEY SHARE", "chat FOR NO KEY UPDATE"]
    message = ["clock", "INSERT INTO support_chat_messages"]
    chat_update = ["UPDATE support_chats SET"]
    audit = ["INSERT INTO audit_log"]
    trails: dict[str, list[str]] = {}

    for route, staff in (
        ("accept", team.lucia),
        ("send", team.lucia),
        ("reassign", team.rosa),
        ("close", team.tomas),
    ):
        with counted_statements(db_session) as statements:
            response = await act(db_client, route, staff.headers, chat.id, agent_id=team.tomas.id)
        assert response.status_code in (200, 201), (route, response.text)
        trails[route] = lock_trail(statements)

    assert trails == {
        "accept": [*agent, "invites read", *locks, *message, *chat_update, *audit],
        "send": [*agent, *locks, *message, *chat_update, *audit],
        "reassign": [
            "users FOR SHARE",
            "chat read",
            "users FOR SHARE",
            "invites read",
            "permissions read",
            "pro FOR KEY SHARE",
            "chat FOR NO KEY UPDATE",
            *chat_update,
            *audit,
        ],
        "close": [*agent, *locks, "clock", *chat_update, *audit],
    }


# --- Logs, Sentry and the audit rows --------------------------------------------------------


async def test_logs_and_audit_rows_carry_ids_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    team: Team,
    caplog: pytest.LogCaptureFixture,
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))

    with caplog.at_level(logging.DEBUG):
        accepted = await accept(db_client, team.lucia, chat.id)
        sent = await send(db_client, team.lucia, chat.id, BODY)
        refused = await send(db_client, team.tomas, chat.id)
        handed = await reassign(db_client, team.rosa, chat.id, team.tomas.id)
        closed = await close(db_client, team.tomas, chat.id)

    assert [r.status_code for r in (accepted, sent, refused, handed, closed)] == [
        200,
        201,
        403,
        200,
        200,
    ]
    events = {r.getMessage(): r.__dict__ for r in caplog.records if r.name.endswith("actions")}
    message_id = accepted.json()["message"]["id"]
    assert {
        name: {key: events[name].get(key) for key in ("chat_id", "message_id", "staff_id")}
        for name in events
    } == {
        "support_chat_accepted": {
            "chat_id": str(chat.id),
            "message_id": message_id,
            "staff_id": str(team.lucia.id),
        },
        "support_chat_staff_message_sent": {
            "chat_id": str(chat.id),
            "message_id": sent.json()["id"],
            "staff_id": str(team.lucia.id),
        },
        "support_chat_reassigned": {
            "chat_id": str(chat.id),
            "message_id": None,
            "staff_id": str(team.rosa.id),
        },
        "support_chat_closed": {
            "chat_id": str(chat.id),
            "message_id": None,
            "staff_id": str(team.tomas.id),
        },
    }
    assert events["support_chat_accepted"]["length"] == len(REPLY)
    assert events["support_chat_staff_message_sent"]["length"] == len(BODY)
    assert events["support_chat_reassigned"]["assignee_id"] == str(team.tomas.id)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    rows = await audits(db_session, chat.id)
    # One transaction here: the rows share its now(), so their order is not theirs to say.
    assert sorted(row.action for row in rows) == [
        "support_chat.accept",
        "support_chat.close",
        "support_chat.message_sent",
        "support_chat.reassign",
    ]
    audited = json.dumps([[row.before, row.after, row.reason] for row in rows])
    for leak in LEAKS:
        assert leak not in logs
        assert leak not in audited


@pytest.mark.parametrize("route", ["accept", "send"])
async def test_a_failed_action_sends_no_text_to_sentry_or_the_logs(
    db_session: AsyncSession,
    team: Team,
    sentry_transport: MemoryTransport,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    route: str,
) -> None:
    async def fail(self: AuditService, *args: object, **kwargs: object) -> None:
        raise RuntimeError("probe failure")

    monkeypatch.setattr(AuditService, "record_staff_action", fail)
    at = await clock(db_session)
    first, second = await pros(db_session, 2)
    chat = (
        await chat_of(db_session, first, REQUESTED, at=at(0))
        if route == "accept"
        else await chat_of(db_session, second, OPEN, at=at(0), agent=team.lucia)
    )
    app = _app(make_settings(sentry_dsn=TEST_DSN), db_session)

    with caplog.at_level(logging.DEBUG):
        async with _client(app) as client:
            response = await act(client, route, team.lucia.headers, chat.id)
    sentry_sdk.flush()

    assert response.status_code == 500
    payloads = _payloads(sentry_transport)
    assert any('"exception"' in p for p in payloads), "no event was captured"
    wire = "\n".join(payloads)
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    for leak in LEAKS:
        assert leak not in response.text
        assert leak not in wire
        assert leak not in logs


# --- The admins' badge: the chats whose assignee cannot attend them (N1, #724) ---------------


async def test_a_deactivated_agents_chats_reach_every_admins_badge(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """A deactivated agent (#722) keeps their open chats, and only an admin can hand them
    over: so each admin's badge counts them, while they have a message of the pro after that
    admin's own read position. An agent's badge stays their own chats."""
    at = await clock(db_session)
    first, second, third = await pros(db_session, 3)
    lucias = await chat_of(db_session, first, OPEN, at=at(0), agent=team.lucia)
    tomas = await chat_of(db_session, second, OPEN, at=at(0), agent=team.tomas)
    rosas = await chat_of(db_session, third, OPEN, at=at(0), agent=team.rosa)
    for chat, pro in ((lucias, first), (tomas, second), (rosas, third)):
        await write(db_session, chat, pro, 1, team=False)
    other_admin = await _user(db_session, UserRole.ADMIN, first_name="Olga")
    assert await summary(db_client, team.rosa) == {"requested": 0, "unread_chats": 1}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 0}

    deactivated = await deactivate(db_client, team.rosa.headers, team.lucia.id)

    assert deactivated.status_code == 200, deactivated.text
    assert await summary(db_client, team.rosa) == {"requested": 0, "unread_chats": 2}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 1}
    assert await summary(db_client, team.tomas) == {"requested": 0, "unread_chats": 1}
    # Each admin's own read position decides.
    [message] = await messages_of(db_session, lucias.id)
    assert (await read_up_to(db_client, team.rosa, lucias.id, message.id)).status_code == 200
    assert await summary(db_client, team.rosa) == {"requested": 0, "unread_chats": 1}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 1}
    # The pro writes again: back on Rosa's badge.
    again = await db_client.post(
        f"{PRO_BASE}/{lucias.id}/messages", json={"body": BODY}, headers=first.headers
    )
    assert again.status_code == 201, again.text
    assert await summary(db_client, team.rosa) == {"requested": 0, "unread_chats": 2}
    # Handed over to Tomás: his badge, no longer the admins'.
    assert (await reassign(db_client, team.rosa, lucias.id, team.tomas.id)).status_code == 200
    assert await summary(db_client, team.rosa) == {"requested": 0, "unread_chats": 1}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 0}
    assert await summary(db_client, team.tomas) == {"requested": 0, "unread_chats": 2}


async def test_the_chats_of_an_agent_without_support_chat_reach_every_admins_badge(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    """An agent keeps their open chats when support_chat is turned off, and the routes refuse
    them (#724): what the pro writes then is on each admin's badge, not on nobody's, until the
    permission is back or an admin hands the chat over. The other six permissions, which the
    agent may keep, say nothing here."""
    at = await clock(db_session)
    first, second, third = await pros(db_session, 3)
    lucias = await chat_of(db_session, first, OPEN, at=at(0), agent=team.lucia)
    tomas = await chat_of(db_session, second, OPEN, at=at(0), agent=team.tomas)
    rosas = await chat_of(db_session, third, OPEN, at=at(0), agent=team.rosa)
    for chat, pro in ((tomas, second), (rosas, third)):
        await write(db_session, chat, pro, 1, team=False)
    other_admin = await _user(db_session, UserRole.ADMIN, first_name="Olga")

    async def turn(granted: bool) -> None:
        response = await set_permission(
            db_client, team.rosa.headers, team.lucia.id, "support_chat", granted
        )
        assert response.status_code == 200, response.text

    await turn(False)
    # Nothing of the pro's to answer yet.
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 0}
    written = await db_client.post(
        f"{PRO_BASE}/{lucias.id}/messages", json={"body": BODY}, headers=first.headers
    )
    assert written.status_code == 201, written.text

    refused = await db_client.get(f"{BASE}/summary", headers=team.lucia.headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (
        403,
        "permission_required",
    )
    assert await summary(db_client, team.rosa) == {"requested": 0, "unread_chats": 2}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 1}
    # An agent's badge stays their own chats.
    assert await summary(db_client, team.tomas) == {"requested": 0, "unread_chats": 1}
    # Turned on again: the chat is Lucía's, and on her badge alone.
    await turn(True)
    assert await summary(db_client, team.lucia) == {"requested": 0, "unread_chats": 1}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 0}
    # Turned off once more and handed over to Tomás: on his.
    await turn(False)
    assert (await reassign(db_client, team.rosa, lucias.id, team.tomas.id)).status_code == 200
    assert await summary(db_client, team.tomas) == {"requested": 0, "unread_chats": 2}
    assert await summary(db_client, other_admin) == {"requested": 0, "unread_chats": 0}


@pytest.mark.parametrize("change", ["suspended", "deleted", "no-longer-staff", "active-admin"])
async def test_an_admins_badge_counts_open_chats_whose_assignee_is_not_active_staff(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, change: str
) -> None:
    """Whatever made the assignee stop being active staff; an assignee who is an active admin
    still attends their chats. Requested and closed chats never count here."""
    at = await clock(db_session)
    first, second, third = await pros(db_session, 3)
    chat = await chat_of(db_session, first, OPEN, at=at(0), agent=team.lucia)
    await write(db_session, chat, first, 1, team=False)
    await chat_of(db_session, second, REQUESTED, at=at(0))
    closed = await chat_of(
        db_session, third, CLOSED, at=at(0), agent=team.tomas, closed=at(5), closer=team.tomas
    )
    await write(db_session, closed, third, 2, team=False)
    values: dict[str, dict[str, object]] = {
        "suspended": {"status": UserStatus.SUSPENDED},
        "deleted": {"status": UserStatus.DELETED, "deleted_at": at(10)},
        "no-longer-staff": {"role": UserRole.CUSTOMER},
        "active-admin": {"role": UserRole.ADMIN},
    }
    await db_session.execute(update(User).where(User.id == team.lucia.id).values(values[change]))
    await db_session.execute(
        update(User).where(User.id == team.tomas.id).values(status=UserStatus.SUSPENDED)
    )
    db_session.expunge_all()
    counted = 0 if change == "active-admin" else 1

    assert await summary(db_client, team.rosa) == {"requested": 1, "unread_chats": counted}
    # An agent's badge stays their own chats.
    agent = await _user(db_session, UserRole.AGENT)
    assert await summary(db_client, agent) == {"requested": 1, "unread_chats": 0}


def test_openapi_documents_the_actions(app: FastAPI) -> None:
    schema = app.openapi()
    paths = schema["paths"]
    accept_route = paths[f"{BASE}/{{chat_id}}/accept"]["post"]
    send_route = paths[f"{BASE}/{{chat_id}}/messages"]["post"]
    close_route = paths[f"{BASE}/{{chat_id}}/close"]["post"]
    reassign_route = paths[f"{BASE}/{{chat_id}}/assignee"]["patch"]

    assert {"200", "401", "403", "404", "409", "422"} <= set(accept_route["responses"])
    assert "support_chat_already_accepted" in accept_route["responses"]["409"]["description"]
    assert {"201", "401", "403", "404", "409", "422", "429"} <= set(send_route["responses"])
    assert "support_chat_not_assignee" in send_route["responses"]["403"]["description"]
    assert "Retry-After" in send_route["responses"]["429"]["headers"]
    assert {"200", "401", "403", "404", "409"} <= set(close_route["responses"])
    assert {"200", "401", "403", "404", "409", "422"} <= set(reassign_route["responses"])
    for code in ("invalid_assignee", "assignee_lacks_permission"):
        assert code in reassign_route["responses"]["422"]["description"]
    components = schema["components"]["schemas"]
    assignee = components["SupportChatAssigneeIn"]
    assert (set(assignee["properties"]), assignee["required"]) == ({"agent_id"}, ["agent_id"])
    assert assignee["additionalProperties"] is False
    assert set(components["SupportChatAcceptOut"]["properties"]) == {"chat", "message"}
