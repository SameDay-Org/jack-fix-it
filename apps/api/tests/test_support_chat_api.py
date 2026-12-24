"""The live support chat, the pro's side (#733): GET /v1/support/chats (their own conversations
with the team, newest first, with unread counts) and POST /v1/support/chats (start one with a
subject). The races on real commits are in tests/test_support_chat_races.py."""

import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
import pytest
import sentry_sdk
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ForbiddenError
from app.modules.support_chat.errors import InvalidSupportChatInputError
from app.modules.support_chat.models import (
    SupportChat,
    SupportChatMessage,
    SupportChatRead,
    SupportChatStatus,
)
from app.modules.support_chat.repository import SupportChatRepository
from app.modules.support_chat.schemas import SupportChatIn
from app.modules.support_chat.service import SupportChatConfig, SupportChatService
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus
from app.observability import JsonFormatter
from app.rate_limit import get_rate_limiter
from tests.conftest import InMemoryRateLimiter, make_settings, quiet_support_chat_notifier
from tests.job_world import LEAKS, JobWorld, Party, build_world
from tests.test_chat_originals import _app, _client
from tests.test_quote_list_api import counted_statements
from tests.test_sentry_scrubbing import TEST_DSN, MemoryTransport, _payloads, sentry_transport

__all__ = ["sentry_transport"]  # a fixture, used by name

BASE = "/v1/support/chats"
SENTINEL: Final = "zqxj-chat-sentinel"
PHONE: Final = "305-555-0177"
SUBJECT: Final = f"Payout missing {SENTINEL}, call {PHONE}"
THEIRS: Final = "zqxj-the-other-pros-subject"
BODY: Final = "zqxj-a-message-body"
TEXT_LEAKS = (SENTINEL, PHONE, THEIRS, BODY, *LEAKS)
NOW = 1_800_000_000.0  # a fixed clock, so no test straddles two rate-limit windows

VALIDATION_ERROR = {"error": {"code": "validation_error", "message": "The request is invalid."}}
FORBIDDEN = {"error": {"code": "forbidden", "message": "You do not have access to this resource."}}
RATE_LIMITED = {"error": {"code": "rate_limited", "message": "Too many requests. Try again later."}}
ACTIVE = {
    "error": {
        "code": "support_chat_active",
        "message": "You already have a conversation with the team in progress.",
    }
}
ITEM_KEYS = {
    "id",
    "subject",
    "status",
    "created_at",
    "accepted_at",
    "closed_at",
    "last_message_at",
    "unread_count",
}
PAGE_KEYS = {"items", "next_cursor", "unread_total"}
REQUESTED, OPEN, CLOSED = (
    SupportChatStatus.REQUESTED,
    SupportChatStatus.OPEN,
    SupportChatStatus.CLOSED,
)


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


async def database_now(session: AsyncSession) -> datetime:
    now: datetime = (await session.execute(select(func.now()))).scalar_one()
    return now


async def seed(
    session: AsyncSession,
    pro: Party,
    status: SupportChatStatus = REQUESTED,
    *,
    age: timedelta = timedelta(0),
    subject: str = SUBJECT,
    agent: Party | None = None,
) -> SupportChat:
    """A chat of `pro`, `age` old by the database clock, in `status`. With `agent` it was
    accepted (an open chat always was); without, a closed one was closed unanswered."""
    at = await database_now(session) - age
    accepted = agent is not None
    assert accepted or status is not OPEN
    chat = SupportChat(
        pro_user_id=pro.id,
        subject=subject,
        status=status,
        created_at=at,
        assigned_agent_id=agent.id if agent is not None and status is not REQUESTED else None,
        accepted_at=at if accepted and status is not REQUESTED else None,
        last_message_at=at if accepted and status is not REQUESTED else None,
        closed_at=at if status is CLOSED else None,
    )
    session.add(chat)
    await session.flush()
    return chat


async def say(
    session: AsyncSession, chat: SupportChat, sender: Party, minute: int, *, team: bool
) -> SupportChatMessage:
    """A message in `chat`, `minute` minutes after the chat began."""
    message = SupportChatMessage(
        chat_id=chat.id,
        sender_id=sender.id,
        from_staff=team,
        body=BODY,
        created_at=chat.created_at + timedelta(minutes=minute),
    )
    session.add(message)
    await session.flush()
    return message


async def mark(
    session: AsyncSession, chat: SupportChat, reader: Party, message: SupportChatMessage
) -> None:
    """`reader`'s read marker in `chat`, at `message`."""
    session.add(
        SupportChatRead(
            chat_id=chat.id,
            user_id=reader.id,
            last_read_message_id=message.id,
            last_read_message_at=message.created_at,
        )
    )
    await session.flush()


async def rows(session: AsyncSession) -> list[SupportChat]:
    statement = (
        select(SupportChat)
        .order_by(SupportChat.created_at, SupportChat.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def start(
    client: httpx.AsyncClient, party: Party, subject: object = SUBJECT
) -> httpx.Response:
    return await client.post(BASE, json={"subject": subject}, headers=party.headers)


def ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    assert set(response.json()) == PAGE_KEYS
    return [item["id"] for item in response.json()["items"]]


def unread(response: httpx.Response) -> dict[str, int]:
    assert response.status_code == 200, response.text
    return {item["id"]: item["unread_count"] for item in response.json()["items"]}


def limited_app(session: AsyncSession, **settings: object) -> tuple[FastAPI, InMemoryRateLimiter]:
    app = _app(make_settings(**settings), session)
    limiter = InMemoryRateLimiter(lambda: NOW)
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    return app, limiter


# --- Starting a chat -------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["pro", "pro_without_profile"])
async def test_a_pro_starts_a_chat_named_by_its_subject(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    party: Party = getattr(world, who)

    response = await start(db_client, party, f"  {SUBJECT}\n ")

    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    answer = response.json()
    assert set(answer) == ITEM_KEYS
    # Trimmed, and otherwise as typed: the team may need the phone to reach the pro.
    assert (answer["subject"], answer["status"], answer["unread_count"]) == (
        SUBJECT,
        "requested",
        0,
    )
    assert (answer["accepted_at"], answer["closed_at"], answer["last_message_at"]) == (
        None,
        None,
        None,
    )
    [chat] = await rows(db_session)
    assert (str(chat.id), chat.pro_user_id, chat.subject) == (answer["id"], party.id, SUBJECT)
    assert (chat.status, chat.assigned_agent_id, chat.accepted_at) == (REQUESTED, None, None)
    assert (chat.last_message_at, chat.closed_at, chat.closed_by_id) == (None, None, None)


@pytest.mark.parametrize(
    "data",
    [
        {"subject": ""},
        {"subject": " \n\t "},
        {"subject": "\u00a0\u2003"},
        {"subject": "x" * 81},
        {"subject": "nul \x00 byte"},
        {"subject": None},
        {"subject": 5},
        {"subject": [SUBJECT]},
        {},
        {"subject": SUBJECT, "status": "open"},
        {"subject": SUBJECT, "pro_user_id": str(uuid.uuid4())},
        {"subject": SUBJECT, "assigned_agent_id": str(uuid.uuid4())},
        {"subject": SUBJECT, "body": BODY},
    ],
    ids=lambda data: ",".join(f"{key}:{value!r:.12}" for key, value in data.items()) or "empty",
)
async def test_an_invalid_subject_is_422_and_stores_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, data: dict[str, Any]
) -> None:
    response = await db_client.post(BASE, json=data, headers=world.pro.headers)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await rows(db_session) == []


async def test_the_longest_subject_is_accepted(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    response = await start(db_client, world.pro, "é" * 80)

    assert response.status_code == 201, response.text
    assert [len(chat.subject) for chat in await rows(db_session)] == [80]


async def account_of(session: AsyncSession, party: Party) -> UserAccount:
    account = await UserService(session).get_by_id(party.id)
    assert account is not None
    return account


@pytest.mark.parametrize("subject", ["", " \n "], ids=["empty", "blank"])
async def test_a_subject_the_database_refuses_is_a_422_not_a_500(
    db_session: AsyncSession, world: JobWorld, subject: str
) -> None:
    """The schema trims and bounds a subject first. Should one it lets through still be blank
    to Postgres (whose whitespace is the database locale's), the CHECK's refusal is the same
    validation error, and the request's transaction goes on."""
    service = SupportChatService(
        db_session, SupportChatConfig.from_settings(make_settings()), quiet_support_chat_notifier()
    )
    pro = await account_of(db_session, world.pro)

    with pytest.raises(InvalidSupportChatInputError):
        await service.create(pro, SupportChatIn.model_construct(subject=subject))

    assert await rows(db_session) == []
    created = await service.create(pro, SupportChatIn(subject=SUBJECT))
    assert [chat.id for chat in await rows(db_session)] == [created.id]


# --- One active chat per pro -----------------------------------------------------------------


@pytest.mark.parametrize("status", [REQUESTED, OPEN])
async def test_a_second_chat_is_refused_while_one_is_active(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    status: SupportChatStatus,
) -> None:
    await seed(db_session, world.pro, status, agent=world.agent if status is OPEN else None)
    [active] = await rows(db_session)
    before = (active.id, active.subject, active.status, active.updated_at)

    response = await start(db_client, world.pro, "Another question")

    assert (response.status_code, response.json()) == (409, ACTIVE)
    assert response.headers["Cache-Control"] == "no-store"
    [chat] = await rows(db_session)
    assert (chat.id, chat.subject, chat.status, chat.updated_at) == before
    assert (chat.subject, chat.status) == (SUBJECT, status)


async def test_closed_chats_and_another_pros_active_one_do_not_block(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    await seed(db_session, world.pro, CLOSED, age=timedelta(days=2), agent=world.agent)
    await seed(db_session, world.pro, CLOSED, age=timedelta(days=1))
    theirs = await seed(db_session, world.other_pro, REQUESTED, subject=THEIRS)

    response = await start(db_client, world.pro)
    again = await start(db_client, world.other_pro)

    assert response.status_code == 201, response.text
    assert THEIRS not in response.text
    # The other pro's own active chat still refuses the other pro, and tells nothing of it.
    assert (again.status_code, again.json()) == (409, ACTIVE)
    stored = await rows(db_session)
    mine = [chat.status for chat in stored if chat.pro_user_id == world.pro.id]
    others = [(chat.id, chat.status) for chat in stored if chat.pro_user_id == world.other_pro.id]
    assert (mine, others) == ([CLOSED, CLOSED, REQUESTED], [(theirs.id, REQUESTED)])


# --- Who may call what -----------------------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_no_token_is_401(db_client: httpx.AsyncClient, method: str) -> None:
    response = await db_client.request(method, BASE, json={"subject": SUBJECT})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


@pytest.mark.parametrize("who", ["customer", "agent", "admin"])
async def test_only_pros_list_and_start_chats(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    party: Party = getattr(world, who)
    chat = await seed(db_session, world.pro, OPEN, agent=world.agent)
    await say(db_session, chat, world.agent, 1, team=True)

    listed = await db_client.get(BASE, headers=party.headers)
    started = await start(db_client, party)

    # The team works the chats through the panel's routes, never these: even the assigned
    # agent and the admin are refused here.
    assert [(r.status_code, r.json()) for r in (listed, started)] == [(403, FORBIDDEN)] * 2
    assert all(r.headers["Cache-Control"] == "no-store" for r in (listed, started))
    assert all(leak not in r.text for r in (listed, started) for leak in TEXT_LEAKS)
    assert [row.id for row in await rows(db_session)] == [chat.id]


@pytest.mark.parametrize("who", ["customer", "agent", "admin"])
async def test_the_service_refuses_another_role_whatever_the_route_let_through(
    db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    service = SupportChatService(
        db_session, SupportChatConfig.from_settings(make_settings()), quiet_support_chat_notifier()
    )
    account = await account_of(db_session, getattr(world, who))
    await seed(db_session, world.pro, CLOSED)

    with pytest.raises(ForbiddenError):
        await service.mine(account, limit=None, cursor=None)
    with pytest.raises(ForbiddenError):
        await service.create(account, SupportChatIn(subject=SUBJECT))

    assert len(await rows(db_session)) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"status": UserStatus.DELETED, "deleted_at": func.now()},
        {"status": UserStatus.SUSPENDED},
        {"role": UserRole.CUSTOMER},
        {"role": UserRole.AGENT},
    ],
    ids=["deleted", "suspended", "now-a-customer", "now-an-agent"],
)
async def test_an_account_that_stopped_being_an_active_pro_starts_no_chat(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
) -> None:
    """The request was authenticated as an active pro; by the time the create reads the
    account under its lock, it is one no more. Nothing is written."""
    read_under_lock = UserService.get_current_shared

    async def changed_meanwhile(self: UserService, user_id: uuid.UUID) -> UserAccount | None:
        await db_session.execute(update(User).where(User.id == user_id).values(**change))
        return await read_under_lock(self, user_id)

    monkeypatch.setattr(UserService, "get_current_shared", changed_meanwhile)

    response = await start(db_client, world.pro)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await rows(db_session) == []


# --- The list --------------------------------------------------------------------------------


async def test_the_list_is_the_callers_own_chats_newest_first(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    me, them = world.pro.headers, world.other_pro.headers
    oldest = await seed(db_session, world.pro, CLOSED, age=timedelta(hours=3), agent=world.agent)
    middle = await seed(db_session, world.pro, CLOSED, age=timedelta(hours=2), subject="Unanswered")
    newest = await seed(db_session, world.pro, OPEN, age=timedelta(hours=1), agent=world.agent)
    theirs = await seed(
        db_session, world.other_pro, REQUESTED, age=timedelta(minutes=30), subject=THEIRS
    )
    theirs_older = await seed(
        db_session, world.other_pro, CLOSED, age=timedelta(hours=5), subject=THEIRS
    )

    first = await db_client.get(BASE, params={"limit": 2}, headers=me)
    cursor = first.json()["next_cursor"]
    second = await db_client.get(BASE, params={"limit": 2, "cursor": cursor}, headers=me)
    everything = await db_client.get(BASE, headers=me)
    # The same cursor in another pro's hands only positions their own list: their chats older
    # than it, never the first pro's (whose oldest is older than the cursor too).
    others = await db_client.get(BASE, params={"cursor": cursor}, headers=them)
    other_pro = await db_client.get(BASE, headers=them)

    assert ids(first) == [str(newest.id), str(middle.id)]
    assert ids(second) == [str(oldest.id)]
    assert second.json()["next_cursor"] is None
    assert ids(everything) == [str(newest.id), str(middle.id), str(oldest.id)]
    assert everything.json()["next_cursor"] is None
    assert ids(others) == [str(theirs_older.id)]
    assert ids(other_pro) == [str(theirs.id), str(theirs_older.id)]
    mine, not_mine = (first, second, everything), (others, other_pro)
    assert all(page.headers["Cache-Control"] == "no-store" for page in (*mine, *not_mine))
    # Each pro reads their own subjects and never the other's.
    assert all(THEIRS not in page.text for page in mine)
    assert all(SENTINEL not in page.text and "Unanswered" not in page.text for page in not_mine)
    items = [item for page in (*mine, *not_mine) for item in page.json()["items"]]
    assert len(items) == 9
    assert all(set(item) == ITEM_KEYS for item in items)
    opened, unanswered, done = everything.json()["items"]
    assert opened == {
        "id": str(newest.id),
        "subject": SUBJECT,
        "status": "open",
        "created_at": opened["created_at"],
        "accepted_at": opened["created_at"],
        "closed_at": None,
        "last_message_at": opened["created_at"],
        "unread_count": 0,
    }
    assert datetime.fromisoformat(opened["created_at"]) == newest.created_at
    assert (unanswered["subject"], unanswered["status"]) == ("Unanswered", "closed")
    assert (unanswered["accepted_at"], unanswered["last_message_at"]) == (None, None)
    assert (done["status"], done["closed_at"], done["accepted_at"]) == (
        "closed",
        done["created_at"],
        done["created_at"],
    )


async def test_chats_of_one_instant_page_by_id(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    pair = [await seed(db_session, world.pro, CLOSED, age=timedelta(hours=1)) for _ in range(2)]
    assert pair[0].created_at == pair[1].created_at
    expected = sorted((str(chat.id) for chat in pair), key=uuid.UUID, reverse=True)

    first = await db_client.get(BASE, params={"limit": 1}, headers=world.pro.headers)
    second = await db_client.get(
        BASE,
        params={"limit": 1, "cursor": first.json()["next_cursor"]},
        headers=world.pro.headers,
    )

    assert ids(first) + ids(second) == expected
    assert second.json()["next_cursor"] is None


async def test_the_page_size_comes_from_settings_and_is_capped(
    db_session: AsyncSession, world: JobWorld
) -> None:
    for hours in range(1, 4):
        await seed(db_session, world.pro, CLOSED, age=timedelta(hours=hours))
    app, _ = limited_app(db_session, request_list_default_limit=1, request_list_max_limit=2)

    async with _client(app) as client:
        default = await client.get(BASE, headers=world.pro.headers)
        capped = await client.get(BASE, params={"limit": 50}, headers=world.pro.headers)

    assert (len(ids(default)), len(ids(capped))) == (1, 2)


@pytest.mark.parametrize(
    "params",
    [{"cursor": "!!"}, {"cursor": "bm90LWEtY3Vyc29y"}, {"cursor": "x" * 201}, {"limit": 0}],
    ids=["not-base64", "not-a-cursor", "too-long", "limit-0"],
)
async def test_a_bad_cursor_or_limit_is_422(
    db_client: httpx.AsyncClient, world: JobWorld, params: dict[str, Any]
) -> None:
    response = await db_client.get(BASE, params=params, headers=world.pro.headers)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


# --- Unread counts ---------------------------------------------------------------------------


async def test_unread_counts_are_the_teams_messages_after_the_pros_own_marker(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    pro, agent, admin = world.pro, world.agent, world.admin
    live = await seed(db_session, pro, OPEN, agent=agent)
    unanswered = await seed(db_session, pro, CLOSED, age=timedelta(hours=1))
    read = await seed(db_session, pro, CLOSED, age=timedelta(hours=2), agent=agent)
    unseen = await seed(db_session, pro, CLOSED, age=timedelta(hours=3), agent=agent)
    theirs = await seed(db_session, world.other_pro, OPEN, agent=agent, subject=THEIRS)
    # unanswered: closed with no message at all.
    # live: the pro read the first answer; two more came, one from the admin; the pro's own
    # messages never count, wherever they fall.
    seen = await say(db_session, live, agent, 1, team=True)
    await say(db_session, live, pro, 2, team=False)
    await say(db_session, live, agent, 3, team=True)
    await say(db_session, live, admin, 4, team=True)
    await say(db_session, live, pro, 5, team=False)
    await mark(db_session, live, pro, seen)
    # read: the pro's marker is at the last message.
    await say(db_session, read, agent, 1, team=True)
    await mark(db_session, read, pro, await say(db_session, read, agent, 2, team=True))
    # unseen: no marker of the pro. The agent's own marker, at the end, is the agent's.
    await say(db_session, unseen, agent, 1, team=True)
    await mark(db_session, unseen, agent, await say(db_session, unseen, agent, 2, team=True))
    # Another pro's chat: three unread, theirs alone.
    for minute in range(1, 4):
        await say(db_session, theirs, agent, minute, team=True)

    everything = await db_client.get(BASE, headers=pro.headers)
    first_page = await db_client.get(BASE, params={"limit": 1}, headers=pro.headers)
    other = await db_client.get(BASE, headers=world.other_pro.headers)

    assert unread(everything) == {
        str(live.id): 2,
        str(unanswered.id): 0,
        str(read.id): 0,
        str(unseen.id): 2,
    }
    assert everything.json()["unread_total"] == 4
    # The total counts every chat of the pro, whatever the page holds.
    assert unread(first_page) == {str(live.id): 2}
    assert first_page.json()["unread_total"] == 4
    assert (unread(other), other.json()["unread_total"]) == ({str(theirs.id): 3}, 3)
    assert all(BODY not in page.text for page in (everything, first_page, other))


async def test_a_marker_or_a_message_in_another_pros_chat_gives_no_access(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """The tables accept any user as a reader or a sender (#774, N2): a row of the caller's in
    someone else's chat is no proof of anything. Only `support_chats.pro_user_id` is."""
    pro, agent = world.pro, world.agent
    theirs = await seed(db_session, world.other_pro, OPEN, agent=agent, subject=THEIRS)
    first = await say(db_session, theirs, agent, 1, team=True)
    await say(db_session, theirs, agent, 2, team=True)
    # Rows no route writes: the pro as a reader of, and a sender in, the other pro's chat.
    await mark(db_session, theirs, pro, first)
    await say(db_session, theirs, pro, 3, team=False)
    await say(db_session, theirs, pro, 4, team=True)

    nothing = await db_client.get(BASE, headers=pro.headers)

    assert (ids(nothing), nothing.json()["unread_total"]) == ([], 0)
    assert all(leak not in nothing.text for leak in TEXT_LEAKS)
    # Nor does the other pro's active chat stand in the way of the pro's own.
    started = await start(db_client, pro)
    assert started.status_code == 201, started.text
    mine = await db_client.get(BASE, headers=pro.headers)
    assert (ids(mine), mine.json()["unread_total"]) == ([started.json()["id"]], 0)
    assert THEIRS not in mine.text
    # The other pro's own count is theirs: the pro's planted marker moved nothing of it.
    other = await db_client.get(BASE, headers=world.other_pro.headers)
    assert (unread(other), other.json()["unread_total"]) == ({str(theirs.id): 3}, 3)


async def test_another_users_marker_in_the_pros_chat_reads_nothing_for_the_pro(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await seed(db_session, world.pro, OPEN, agent=world.agent)
    await say(db_session, chat, world.agent, 1, team=True)
    last = await say(db_session, chat, world.agent, 2, team=True)
    for reader in (world.other_pro, world.agent, world.customer):
        await mark(db_session, chat, reader, last)

    listed = await db_client.get(BASE, headers=world.pro.headers)

    assert (unread(listed), listed.json()["unread_total"]) == ({str(chat.id): 2}, 2)


async def test_the_list_costs_the_same_statements_for_one_chat_as_for_many(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    counts: list[int] = []
    for extra in (0, 4):
        for hours in range(extra):
            chat = await seed(
                db_session, world.pro, CLOSED, age=timedelta(hours=hours + 1), agent=world.agent
            )
            await say(db_session, chat, world.agent, 1, team=True)
        if not extra:
            first = await seed(db_session, world.pro, OPEN, agent=world.agent)
            await say(db_session, first, world.agent, 1, team=True)
        db_session.expunge_all()  # nothing served from the identity map
        with counted_statements(db_session) as statements:
            listed = await db_client.get(BASE, headers=world.pro.headers)
        assert listed.json()["unread_total"] == 1 + extra
        # The page, and one statement for every count.
        assert sum("support_chat" in statement for statement in statements) == 2
        counts.append(len(statements))
    assert counts[0] == counts[1]


# --- The rate limit --------------------------------------------------------------------------


async def test_creates_are_rate_limited_per_pro_and_a_refused_one_counts(
    db_session: AsyncSession, world: JobWorld
) -> None:
    app, limiter = limited_app(
        db_session, support_chat_create_limit=3, support_chat_create_window_seconds=3_600
    )
    async with _client(app) as client:
        # A refused attempt counts: the limit bounds the attempts, not the chats.
        statuses = [
            (await start(client, world.pro, "")).status_code,
            (await start(client, world.pro)).status_code,
            (await start(client, world.pro)).status_code,
        ]
        limited = await start(client, world.pro)
        other = await start(client, world.other_pro)
        mine = await client.get(BASE, headers=world.pro.headers)
        customer = await start(client, world.customer)

    assert statuses == [422, 201, 409]
    assert (limited.status_code, limited.json()) == (429, RATE_LIMITED)
    assert int(limited.headers["Retry-After"]) > 0
    # Another pro has their own count, and reading is not limited.
    assert (other.status_code, mine.status_code) == (201, 200)
    # Another role is refused before anything is counted.
    assert customer.status_code == 403
    window = int(NOW // 3_600)
    assert dict(limiter.counts) == {
        f"support_chat_create:{world.pro.id}:{window}": 4,
        f"support_chat_create:{world.other_pro.id}:{window}": 1,
    }
    assert len(await rows(db_session)) == 2


async def test_a_body_the_parser_refuses_spends_no_create(
    db_session: AsyncSession, world: JobWorld
) -> None:
    """The count's boundary: a create whose body was parsed counts, its subject's 422 and the
    409 too (above). A body the JSON parser refuses never reaches the route: it spends no
    slot, so two of them leave the limit of two for a create."""
    app, limiter = limited_app(
        db_session, support_chat_create_limit=2, support_chat_create_window_seconds=3_600
    )
    headers = {**world.pro.headers, "Content-Type": "application/json"}
    async with _client(app) as client:
        refused = [
            await client.post(BASE, content=raw, headers=headers)
            for raw in (b'{"subject": ', b"not json")
        ]
        created = await start(client, world.pro)

    assert [(r.status_code, r.json()) for r in refused] == [(422, VALIDATION_ERROR)] * 2
    assert created.status_code == 201, created.text
    window = int(NOW // 3_600)
    assert dict(limiter.counts) == {f"support_chat_create:{world.pro.id}:{window}": 1}
    assert [str(chat.id) for chat in await rows(db_session)] == [created.json()["id"]]


def test_the_limit_is_a_setting_with_its_documented_default() -> None:
    settings = make_settings()

    assert (settings.support_chat_create_limit, settings.support_chat_create_window_seconds) == (
        5,
        3_600,
    )
    example = (Path(__file__).parents[1] / ".env.example").read_text(encoding="utf-8")
    assert "\nSUPPORT_CHAT_CREATE_LIMIT=5\n" in example
    assert "\nSUPPORT_CHAT_CREATE_WINDOW_SECONDS=3600\n" in example
    with pytest.raises(ValidationError):
        make_settings(support_chat_create_limit=0)


# --- Logs, Sentry and the contract -----------------------------------------------------------


async def test_logs_carry_ids_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        created = await start(db_client, world.pro)
        refused = await start(db_client, world.pro, f"Second try {SENTINEL}")
        invalid = await start(db_client, world.pro, f"{SUBJECT} " * 3)
        listed = await db_client.get(BASE, headers=world.pro.headers)

    assert [r.status_code for r in (created, refused, invalid, listed)] == [201, 409, 422, 200]
    [written] = [r for r in caplog.records if r.getMessage() == "support_chat_created"]
    assert written.levelno == logging.INFO
    assert (written.__dict__["chat_id"], written.__dict__["user_id"]) == (
        created.json()["id"],
        str(world.pro.id),
    )
    [conflict] = [r for r in caplog.records if r.getMessage() == "support_chat_create_refused"]
    assert conflict.__dict__["user_id"] == str(world.pro.id)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    assert created.json()["id"] in logs
    for leak in (*TEXT_LEAKS, "Second try", "María"):
        assert leak not in logs


async def test_a_failed_write_sends_no_subject_to_sentry_or_the_logs(
    db_session: AsyncSession,
    world: JobWorld,
    sentry_transport: MemoryTransport,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _app(make_settings(sentry_dsn=TEST_DSN), db_session)

    async def fail(self: SupportChatRepository, chat: SupportChat) -> SupportChat:
        raise RuntimeError("probe failure")

    monkeypatch.setattr(SupportChatRepository, "add", fail)
    with caplog.at_level(logging.DEBUG):
        async with _client(app) as client:
            response = await start(client, world.pro)
    sentry_sdk.flush()

    assert response.status_code == 500
    payloads = _payloads(sentry_transport)
    assert any('"exception"' in p for p in payloads), "no event was captured"
    wire = "\n".join(payloads)
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    for leak in TEXT_LEAKS:
        assert leak not in response.text
        assert leak not in wire
        assert leak not in logs


def test_openapi_documents_both_routes(app: FastAPI) -> None:
    schema = app.openapi()
    listing, create = schema["paths"][BASE]["get"], schema["paths"][BASE]["post"]

    assert {"200", "401", "403", "422"} <= set(listing["responses"])
    assert {"201", "401", "403", "409", "422", "429"} <= set(create["responses"])
    assert "support_chat_active" in create["responses"]["409"]["description"]
    assert "Retry-After" in create["responses"]["429"]["headers"]
    body = schema["components"]["schemas"]["SupportChatIn"]
    assert (set(body["properties"]), body["required"]) == ({"subject"}, ["subject"])
    assert body["additionalProperties"] is False
    assert (
        body["properties"]["subject"]["minLength"],
        body["properties"]["subject"]["maxLength"],
    ) == (
        1,
        80,
    )
    assert set(schema["components"]["schemas"]["SupportChatOut"]["properties"]) == ITEM_KEYS
    assert set(schema["components"]["schemas"]["SupportChatPage"]["properties"]) == PAGE_KEYS
