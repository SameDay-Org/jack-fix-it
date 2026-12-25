"""The live support chat, the team's side (#735): the panel's inbox in three groups
(GET /v1/admin/support/chats), its counts (GET .../summary), any conversation's thread
(GET .../{id}/messages) and each staff member's own read position (POST .../{id}/read)."""

import base64
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

import httpx
import pytest
import sentry_sdk
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ForbiddenError
from app.modules.audit.models import AuditLog
from app.modules.support_chat.erasure import erase_support_chats
from app.modules.support_chat.inbox import SupportChatInboxService
from app.modules.support_chat.models import (
    SupportChat,
    SupportChatMessage,
    SupportChatRead,
    SupportChatStatus,
)
from app.modules.support_chat.repository import SupportChatRepository
from app.modules.support_chat.service import SupportChatConfig
from app.modules.users.models import User
from app.modules.users.types import ERASED_TEXT, UserRole, UserStatus
from app.observability import JsonFormatter
from tests.conftest import make_settings
from tests.job_world import JobWorld, Party, _user, build_world
from tests.test_chat_originals import _app, _client
from tests.test_quote_list_api import counted_statements
from tests.test_sentry_scrubbing import TEST_DSN, MemoryTransport, _payloads, sentry_transport
from tests.test_support_chat_api import (
    BODY,
    CLOSED,
    FORBIDDEN,
    OPEN,
    REQUESTED,
    SENTINEL,
    SUBJECT,
    TEXT_LEAKS,
    VALIDATION_ERROR,
    account_of,
    database_now,
    mark,
)

__all__ = ["sentry_transport"]  # a fixture, used by name

Query = str | int  # a query parameter's value

BASE: Final = "/v1/admin/support/chats"
NOT_FOUND = {"error": {"code": "not_found", "message": "Resource not found."}}
INVALID_MESSAGE = {
    "error": {"code": "invalid_message", "message": "The message is not in this conversation."}
}
ITEM_KEYS = {
    "id",
    "subject",
    "status",
    "pro_first_name",
    "pro_deleted",
    "assignee_id",
    "assignee_first_name",
    "closed_by_id",
    "closed_by_first_name",
    "created_at",
    "accepted_at",
    "last_message_at",
    "closed_at",
    "unread_count",
}
THREAD_KEYS = {"chat", "items", "next_cursor", "newest_cursor", "more_after", "unread_count"}
MESSAGE_KEYS = {"id", "sender", "staff_first_name", "body", "created_at"}
ROUTES = ("inbox", "summary", "thread", "read")
FIRST_NAMES = ("Ana", "Beto", "Caro", "Dani", "Eli", "Fede")


@dataclass(frozen=True)
class Team:
    lucia: Party  # an agent
    tomas: Party  # another agent
    rosa: Party  # an admin


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


@pytest.fixture
async def team(db_session: AsyncSession) -> Team:
    return Team(
        lucia=await _user(db_session, UserRole.AGENT, first_name="Lucía"),
        tomas=await _user(db_session, UserRole.AGENT, first_name="Tomás"),
        rosa=await _user(db_session, UserRole.ADMIN, first_name="Rosa"),
    )


async def clock(session: AsyncSession) -> Callable[[int], datetime]:
    """Minutes on a fixed base a day before the database's now."""
    base = await database_now(session) - timedelta(days=1)

    def at(minute: int) -> datetime:
        return base + timedelta(minutes=minute)

    return at


async def pros(session: AsyncSession, count: int) -> list[Party]:
    """Pros of their own: each has one requested or open chat at most."""
    return [await _user(session, UserRole.PRO) for _ in range(count)]


async def chat_of(
    session: AsyncSession,
    pro: Party,
    status: SupportChatStatus,
    *,
    at: datetime,
    agent: Party | None = None,
    last: datetime | None = None,
    closed: datetime | None = None,
    closer: Party | None = None,
) -> SupportChat:
    """A chat of `pro` begun `at`. With `agent` it was accepted then (an open chat always was)
    and its newest message is `last` (`at` by default); a closed one was closed `closed`, by
    `closer` (none: the account deletion closed it)."""
    assert agent is None or status is not REQUESTED
    assert agent is not None or status is not OPEN
    assert (closed is not None) == (status is CLOSED)
    chat = SupportChat(
        pro_user_id=pro.id,
        subject=SUBJECT,
        status=status,
        created_at=at,
        assigned_agent_id=agent.id if agent is not None else None,
        accepted_at=at if agent is not None else None,
        last_message_at=(last or at) if agent is not None else None,
        closed_at=closed,
        closed_by_id=closer.id if closer is not None else None,
    )
    session.add(chat)
    await session.flush()
    return chat


async def write(
    session: AsyncSession,
    chat: SupportChat,
    sender: Party,
    minute: int,
    *,
    team: bool,
    body: str = BODY,
) -> SupportChatMessage:
    """A message in `chat`, `minute` minutes after the chat began."""
    message = SupportChatMessage(
        chat_id=chat.id,
        sender_id=sender.id,
        from_staff=team,
        body=body,
        created_at=chat.created_at + timedelta(minutes=minute),
    )
    session.add(message)
    await session.flush()
    return message


async def inbox(
    client: httpx.AsyncClient, party: Party, group: str, **params: Query
) -> httpx.Response:
    return await client.get(BASE, params={"group": group, **params}, headers=party.headers)


def page_ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert set(response.json()) == {"items", "next_cursor"}
    return [item["id"] for item in response.json()["items"]]


async def walk(client: httpx.AsyncClient, party: Party, group: str, limit: int) -> list[str]:
    """Every page of a group, `limit` at a time, following next_cursor to its end: the last page
    with a row offers no cursor, so a group of n rows takes ceil(n / limit) pages."""
    found: list[str] = []
    cursor: str | None = None
    for pages in range(1, 21):
        params: dict[str, Query] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        response = await inbox(client, party, group, **params)
        found += page_ids(response)
        assert all(item["status"] == group for item in response.json()["items"])
        cursor = response.json()["next_cursor"]
        if cursor is None:
            assert pages == max(1, -(-len(found) // limit)), (pages, len(found), limit)
            return found
    raise AssertionError("the pages never end")


def in_order(chats: list[SupportChat], key: str, *, newest_first: bool) -> list[str]:
    ordered = sorted(chats, key=lambda chat: (getattr(chat, key), chat.id), reverse=newest_first)
    return [str(chat.id) for chat in ordered]


def unread_of(response: httpx.Response) -> dict[str, int]:
    assert response.status_code == 200, response.text
    return {item["id"]: item["unread_count"] for item in response.json()["items"]}


async def thread(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, **params: Query
) -> httpx.Response:
    return await client.get(f"{BASE}/{chat_id}/messages", params=params, headers=party.headers)


async def read_up_to(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, up_to: uuid.UUID
) -> httpx.Response:
    return await client.post(
        f"{BASE}/{chat_id}/read", json={"up_to": str(up_to)}, headers=party.headers
    )


async def summary(client: httpx.AsyncClient, party: Party) -> dict[str, int]:
    response = await client.get(f"{BASE}/summary", headers=party.headers)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    answer: dict[str, int] = response.json()
    return answer


async def markers(session: AsyncSession) -> set[tuple[uuid.UUID, uuid.UUID, uuid.UUID]]:
    """(chat, reader, message) of every read marker."""
    statement = select(
        SupportChatRead.chat_id, SupportChatRead.user_id, SupportChatRead.last_read_message_id
    ).execution_options(populate_existing=True)
    return {(chat, user, message) for chat, user, message in await session.execute(statement)}


def when(value: str) -> datetime:
    return datetime.fromisoformat(value)


def b64(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


# --- The inbox ----------------------------------------------------------------------------


async def test_each_group_comes_in_its_own_order_across_pages(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    p = await pros(db_session, 8)
    # The queue to accept: oldest first; p[1] and p[3] began at the same time.
    requested = [
        await chat_of(db_session, p[0], REQUESTED, at=at(3)),
        await chat_of(db_session, p[1], REQUESTED, at=at(1)),
        await chat_of(db_session, p[2], REQUESTED, at=at(2)),
        await chat_of(db_session, p[3], REQUESTED, at=at(1)),
    ]
    # By the latest message, newest first, against the order they began in; a tie at 10.
    opened = [
        await chat_of(db_session, p[4], OPEN, at=at(1), agent=team.lucia, last=at(10)),
        await chat_of(db_session, p[5], OPEN, at=at(2), agent=team.tomas, last=at(5)),
        await chat_of(db_session, p[6], OPEN, at=at(3), agent=team.lucia, last=at(10)),
        await chat_of(db_session, p[7], OPEN, at=at(4), agent=team.lucia, last=at(7)),
    ]
    # By the close, newest first, against their latest message; a tie at 20.
    closed = [
        await chat_of(
            db_session, p[0], CLOSED, at=at(-60), agent=team.lucia, closed=at(20), closer=team.rosa
        ),
        await chat_of(db_session, p[1], CLOSED, at=at(-50), closed=at(15)),
        await chat_of(
            db_session, p[2], CLOSED, at=at(-40), agent=team.tomas, closed=at(20), closer=team.tomas
        ),
        await chat_of(
            db_session, p[3], CLOSED, at=at(-70), agent=team.tomas, closed=at(30), closer=team.rosa
        ),
    ]
    expected = {
        "requested": in_order(requested, "created_at", newest_first=False),
        "open": in_order(opened, "last_message_at", newest_first=True),
        "closed": in_order(closed, "closed_at", newest_first=True),
    }

    for group, order in expected.items():
        whole = await inbox(db_client, team.lucia, group)
        assert page_ids(whole) == order, group
        assert whole.json()["next_cursor"] is None
        for limit in (1, 3, 4):
            assert await walk(db_client, team.lucia, group, limit) == order, (group, limit)
        # Everyone with support_chat sees the same inbox.
        assert page_ids(await inbox(db_client, team.rosa, group)) == order


async def test_a_limit_over_the_maximum_is_capped(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    for i, pro in enumerate(await pros(db_session, 3)):
        await chat_of(db_session, pro, REQUESTED, at=at(i))
    app = _app(make_settings(request_list_default_limit=1, request_list_max_limit=2), db_session)

    async with _client(app) as client:
        default = await inbox(client, team.lucia, "requested")
        capped = await inbox(client, team.lucia, "requested", limit=10_000)

    assert len(page_ids(default)) == 1
    assert len(page_ids(capped)) == 2
    assert capped.json()["next_cursor"] is not None


async def test_a_cursor_positions_only_its_own_group(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    p = await pros(db_session, 4)
    for i in range(2):
        await chat_of(db_session, p[i], REQUESTED, at=at(i))
        await chat_of(db_session, p[i + 2], OPEN, at=at(i), agent=team.lucia)
    of_requested = (await inbox(db_client, team.lucia, "requested", limit=1)).json()
    of_open = (await inbox(db_client, team.lucia, "open", limit=1)).json()
    assert of_requested["next_cursor"] is not None
    assert of_open["next_cursor"] is not None

    for group, cursor in [
        ("open", of_requested["next_cursor"]),
        ("closed", of_requested["next_cursor"]),
        ("requested", of_open["next_cursor"]),
    ]:
        response = await inbox(db_client, team.lucia, group, cursor=cursor)
        assert (response.status_code, response.json()) == (422, VALIDATION_ERROR), group


START = "2030-01-01T00:00:00+00:00"
ONE = uuid.UUID(int=1)


@pytest.mark.parametrize(
    "cursor",
    [
        "not-a-cursor!",
        "é",
        "x" * 201,
        b64(f"{START}|{ONE}"),  # the thread's shape: no group
        b64(f"requested|2030-01-01T00:00:00|{ONE}"),  # no time zone
        b64(f"requested|yesterday|{ONE}"),
        b64(f"requested|{START}|not-a-uuid"),
        b64(f"Requested|{START}|{ONE}"),
        b64(f"requested|{START}|{ONE}|more"),
    ],
    ids=lambda cursor: cursor[:24],
)
async def test_a_bad_cursor_is_422(db_client: httpx.AsyncClient, team: Team, cursor: str) -> None:
    response = await inbox(db_client, team.lucia, "requested", cursor=cursor)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


@pytest.mark.parametrize(
    "params",
    [{}, {"group": "active"}, {"group": "OPEN"}, {"group": ""}, {"group": "open", "limit": 0}],
    ids=["no-group", "active", "upper-case", "empty", "limit-0"],
)
async def test_a_missing_or_unknown_group_is_422(
    db_client: httpx.AsyncClient, team: Team, params: dict[str, Query]
) -> None:
    response = await db_client.get(BASE, params=params, headers=team.lucia.headers)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


async def test_an_item_names_the_pro_the_assignee_and_the_closer_by_first_name(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    waiting = await chat_of(db_session, world.pro, REQUESTED, at=at(1))
    talking = await chat_of(
        db_session, world.other_pro, OPEN, at=at(2), agent=team.tomas, last=at(9)
    )
    done = await chat_of(
        db_session,
        world.pro,
        CLOSED,
        at=at(-30),
        agent=team.tomas,
        closed=at(-10),
        closer=team.rosa,
    )
    await write(db_session, talking, world.other_pro, 3, team=False)

    [requested] = (await inbox(db_client, team.lucia, "requested")).json()["items"]
    [opened] = (await inbox(db_client, team.lucia, "open")).json()["items"]
    [closed] = (await inbox(db_client, team.lucia, "closed")).json()["items"]

    assert set(requested) == set(opened) == set(closed) == ITEM_KEYS
    assert requested == {
        "id": str(waiting.id),
        "subject": SUBJECT,
        "status": "requested",
        "pro_first_name": "María",
        "pro_deleted": False,
        "assignee_id": None,
        "assignee_first_name": None,
        "closed_by_id": None,
        "closed_by_first_name": None,
        "created_at": requested["created_at"],
        "accepted_at": None,
        "last_message_at": None,
        "closed_at": None,
        "unread_count": 0,
    }
    assert when(requested["created_at"]) == waiting.created_at
    # A pro with no first name has none here, and is not deleted.
    assert (opened["id"], opened["pro_first_name"], opened["pro_deleted"]) == (
        str(talking.id),
        None,
        False,
    )
    assert (opened["assignee_id"], opened["assignee_first_name"]) == (str(team.tomas.id), "Tomás")
    assert (when(opened["accepted_at"]), when(opened["last_message_at"])) == (at(2), at(9))
    assert (opened["closed_by_id"], opened["closed_at"], opened["unread_count"]) == (None, None, 1)
    assert (closed["id"], closed["pro_first_name"], closed["assignee_first_name"]) == (
        str(done.id),
        "María",
        "Tomás",
    )
    assert (closed["closed_by_id"], closed["closed_by_first_name"]) == (str(team.rosa.id), "Rosa")
    assert when(closed["closed_at"]) == at(-10)


async def test_a_deleted_pros_chat_shows_no_name_and_the_deletion_closed_it_without_a_closer(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia, last=at(2))
    await write(db_session, chat, world.pro, 1, team=False)
    await write(db_session, chat, team.lucia, 2, team=True)
    await db_session.execute(
        update(User)
        .where(User.id == world.pro.id)
        .values(status=UserStatus.DELETED, deleted_at=func.now())
    )
    await erase_support_chats(db_session, world.pro.id)
    # Its UPDATEs bypass the identity map: the routes share this session, and a request's
    # own session would never hold the seeded rows.
    db_session.expunge_all()

    assert page_ids(await inbox(db_client, team.lucia, "open")) == []
    [item] = (await inbox(db_client, team.lucia, "closed")).json()["items"]
    assert (item["id"], item["subject"], item["status"]) == (str(chat.id), ERASED_TEXT, "closed")
    assert (item["pro_first_name"], item["pro_deleted"]) == (None, True)
    assert (item["assignee_id"], item["assignee_first_name"]) == (str(team.lucia.id), "Lucía")
    assert (item["closed_by_id"], item["closed_by_first_name"]) == (None, None)
    assert item["closed_at"] is not None
    # Its thread still opens for the team, with every body erased.
    opened = await thread(db_client, team.lucia, chat.id)
    assert opened.status_code == 200, opened.text
    assert opened.json()["chat"] == item
    assert [m["body"] for m in opened.json()["items"]] == [ERASED_TEXT, ERASED_TEXT]


# --- Unread counts and the summary -----------------------------------------------------------


async def test_each_staff_member_counts_the_pros_messages_after_their_own_position(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia, last=at(5))
    await write(db_session, chat, world.pro, 1, team=False)
    await write(db_session, chat, team.lucia, 2, team=True)
    third = await write(db_session, chat, world.pro, 3, team=False)
    fourth = await write(db_session, chat, world.pro, 4, team=False)
    fifth = await write(db_session, chat, team.lucia, 5, team=True)
    other = await chat_of(db_session, world.other_pro, OPEN, at=at(0), agent=team.tomas)
    theirs = await write(db_session, other, world.other_pro, 1, team=False)
    await mark(db_session, chat, team.lucia, third)  # the fourth is new to her
    await mark(db_session, chat, team.rosa, fourth)  # a team message after it is no news
    await mark(db_session, chat, world.pro, fifth)  # the pro's own marker counts for nobody else
    await mark(db_session, other, team.tomas, theirs)  # a marker in another chat says nothing here

    for reader, here, there in [(team.lucia, 1, 1), (team.tomas, 3, 0), (team.rosa, 0, 1)]:
        assert unread_of(await inbox(db_client, reader, "open")) == {
            str(chat.id): here,
            str(other.id): there,
        }
        answer = (await thread(db_client, reader, chat.id)).json()
        assert (answer["unread_count"], answer["chat"]["unread_count"]) == (here, here)


async def test_the_summary_counts_the_waiting_chats_and_the_callers_own_chats_with_news(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team
) -> None:
    at = await clock(db_session)
    p = await pros(db_session, 9)
    for i in range(3):
        await chat_of(db_session, p[i], REQUESTED, at=at(i))
    # Lucía's open chats: two with news for her.
    news = await chat_of(db_session, p[3], OPEN, at=at(0), agent=team.lucia)
    await write(db_session, news, p[3], 1, team=False)
    seen = await chat_of(db_session, p[4], OPEN, at=at(0), agent=team.lucia)
    await mark(db_session, seen, team.lucia, await write(db_session, seen, p[4], 1, team=False))
    answered = await chat_of(db_session, p[5], OPEN, at=at(0), agent=team.lucia)
    asked = await write(db_session, answered, p[5], 1, team=False)
    await mark(db_session, answered, team.lucia, asked)
    await write(db_session, answered, team.lucia, 2, team=True)
    read_by_tomas = await chat_of(db_session, p[6], OPEN, at=at(0), agent=team.lucia)
    await mark(
        db_session,
        read_by_tomas,
        team.tomas,
        await write(db_session, read_by_tomas, p[6], 1, team=False),
    )
    # Tomás's: news for him only.
    his = await chat_of(db_session, p[7], OPEN, at=at(0), agent=team.tomas)
    await write(db_session, his, p[7], 1, team=False)
    # Closed with a message nobody read: no longer anyone's to answer.
    done = await chat_of(
        db_session, p[8], CLOSED, at=at(0), agent=team.lucia, closed=at(5), closer=team.lucia
    )
    await write(db_session, done, p[8], 1, team=False)

    assert await summary(db_client, team.lucia) == {"requested": 3, "unread_chats": 2}
    assert await summary(db_client, team.tomas) == {"requested": 3, "unread_chats": 1}
    assert await summary(db_client, team.rosa) == {"requested": 3, "unread_chats": 0}
    [first] = (await thread(db_client, team.lucia, news.id)).json()["items"]
    marked = await read_up_to(db_client, team.lucia, news.id, uuid.UUID(first["id"]))
    assert marked.json() == {"unread_count": 0}
    assert await summary(db_client, team.lucia) == {"requested": 3, "unread_chats": 1}
    assert await summary(db_client, team.tomas) == {"requested": 3, "unread_chats": 1}


async def grow(
    session: AsyncSession, team: Team, group: SupportChatStatus, count: int, start: int
) -> None:
    """`count` more chats in `group`, each with its own pro and a message of the pro, and
    assignees and closers that vary."""
    at = await clock(session)
    staff = (team.lucia, team.tomas, team.rosa)
    for i in range(start, start + count):
        pro = await _user(session, UserRole.PRO, first_name=FIRST_NAMES[i % len(FIRST_NAMES)])
        agent = staff[i % 3]
        if group is REQUESTED:
            await chat_of(session, pro, REQUESTED, at=at(i))
            continue
        closed = at(i + 1) if group is CLOSED else None
        closer = staff[(i + 1) % 3] if group is CLOSED else None
        chat = await chat_of(
            session, pro, group, at=at(i), agent=agent, closed=closed, closer=closer
        )
        await write(session, chat, pro, 0, team=False)


@pytest.mark.parametrize("group", [REQUESTED, OPEN, CLOSED], ids=str)
async def test_a_page_costs_the_same_statements_for_one_chat_as_for_many(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, group: SupportChatStatus
) -> None:
    counts = []
    for count, start in ((1, 0), (5, 1)):
        await grow(db_session, team, group, count, start)
        with counted_statements(db_session) as statements:
            response = await inbox(db_client, team.lucia, group.value)
        assert len(page_ids(response)) == start + count
        # The page, then the unread counts; the names in one statement over users.
        assert sum("support_chat" in statement for statement in statements) == 2
        counts.append(len(statements))
    assert counts[0] == counts[1], counts


async def test_the_summary_and_the_thread_cost_a_fixed_number_of_statements(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    counts: dict[str, list[int]] = {"summary": [], "thread": []}
    for round_ in range(2):
        if round_:
            await grow(db_session, team, REQUESTED, 3, 0)
            await grow(db_session, team, OPEN, 3, 3)
            for minute, writer in enumerate((team.tomas, team.rosa, world.agent), start=2):
                await write(db_session, chat, writer, minute, team=True)
        await write(db_session, chat, team.lucia, 1 if not round_ else 9, team=True)
        with counted_statements(db_session) as statements:
            await summary(db_client, team.lucia)
        assert sum("support_chat" in statement for statement in statements) == 1
        counts["summary"].append(len(statements))
        with counted_statements(db_session) as statements:
            assert (await thread(db_client, team.lucia, chat.id)).status_code == 200
        # The chat, its messages, the unread count; the names in one statement over users.
        assert sum("support_chat" in statement for statement in statements) == 3
        counts["thread"].append(len(statements))
    assert counts["summary"][0] == counts["summary"][1], counts
    assert counts["thread"][0] == counts["thread"][1], counts


# --- The thread ------------------------------------------------------------------------------


async def test_the_thread_shows_the_pros_messages_and_the_teams_with_the_writers_first_name(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia, last=at(4))
    asked = await write(db_session, chat, world.pro, 1, team=False, body="Where is my payout?")
    answered = await write(db_session, chat, team.lucia, 2, team=True, body="Checking now.")
    added = await write(db_session, chat, team.rosa, 3, team=True, body="Sent today.")
    nameless = await write(db_session, chat, world.agent, 4, team=True, body="Anything else?")

    # Everyone with support_chat reads it: the assignee, another agent, an admin.
    for reader in (team.lucia, team.tomas, team.rosa, world.admin):
        response = await thread(db_client, reader, chat.id)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        answer = response.json()
        assert set(answer) == THREAD_KEYS
        assert all(set(message) == MESSAGE_KEYS for message in answer["items"])
        assert [
            (m["id"], m["sender"], m["staff_first_name"], m["body"]) for m in answer["items"]
        ] == [
            (str(nameless.id), "staff", None, "Anything else?"),
            (str(added.id), "staff", "Rosa", "Sent today."),
            (str(answered.id), "staff", "Lucía", "Checking now."),
            (str(asked.id), "pro", None, "Where is my payout?"),
        ]
        assert when(answer["items"][-1]["created_at"]) == asked.created_at
        assert (answer["chat"]["id"], answer["chat"]["assignee_first_name"]) == (
            str(chat.id),
            "Lucía",
        )
        assert (answer["next_cursor"], answer["more_after"]) == (None, False)
        assert answer["newest_cursor"] is not None


async def test_a_requested_or_closed_chat_reads_too(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    waiting = await chat_of(db_session, world.pro, REQUESTED, at=at(0))
    done = await chat_of(
        db_session,
        world.other_pro,
        CLOSED,
        at=at(0),
        agent=team.tomas,
        closed=at(9),
        closer=team.tomas,
    )
    last = await write(db_session, done, world.other_pro, 1, team=False)

    empty = (await thread(db_client, team.lucia, waiting.id)).json()
    old = (await thread(db_client, team.lucia, done.id)).json()

    assert (empty["chat"]["status"], empty["items"], empty["newest_cursor"]) == (
        "requested",
        [],
        None,
    )
    assert (old["chat"]["status"], [m["id"] for m in old["items"]]) == ("closed", [str(last.id)])


async def test_the_thread_pages_back_and_polls_forward(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    sent = [
        await write(db_session, chat, world.pro if i % 2 else team.lucia, i, team=not i % 2)
        for i in range(1, 6)
    ]
    ids = [str(m.id) for m in sent]

    first = (await thread(db_client, team.lucia, chat.id, limit=2)).json()
    older = (
        await thread(db_client, team.lucia, chat.id, limit=2, cursor=first["next_cursor"])
    ).json()
    oldest = (
        await thread(db_client, team.lucia, chat.id, limit=2, cursor=older["next_cursor"])
    ).json()
    quiet = (await thread(db_client, team.lucia, chat.id, after=first["newest_cursor"])).json()

    assert [m["id"] for m in first["items"]] == [ids[4], ids[3]]
    assert [m["id"] for m in older["items"]] == [ids[2], ids[1]]
    assert [m["id"] for m in oldest["items"]] == [ids[0]]
    assert (older["newest_cursor"], oldest["next_cursor"]) == (None, None)
    assert (quiet["items"], quiet["newest_cursor"], quiet["next_cursor"]) == (
        [],
        first["newest_cursor"],
        None,
    )
    later = [await write(db_session, chat, world.pro, i, team=False) for i in (6, 7, 8)]
    new = (
        await thread(db_client, team.lucia, chat.id, limit=2, after=first["newest_cursor"])
    ).json()
    rest = (
        await thread(db_client, team.lucia, chat.id, limit=2, after=new["newest_cursor"])
    ).json()
    assert ([m["id"] for m in new["items"]], new["more_after"]) == (
        [str(later[1].id), str(later[0].id)],
        True,
    )
    assert ([m["id"] for m in rest["items"]], rest["more_after"]) == ([str(later[2].id)], False)
    # Exactly a page of news: nothing waits after it.
    exact = (
        await thread(db_client, team.lucia, chat.id, limit=1, after=new["newest_cursor"])
    ).json()
    assert ([m["id"] for m in exact["items"]], exact["more_after"]) == ([str(later[2].id)], False)


@pytest.mark.parametrize(
    "params",
    [
        {"cursor": "CURSOR", "after": "CURSOR"},
        {"cursor": "", "after": "CURSOR"},
        {"after": ""},
        {"after": SENTINEL},
        {"cursor": b64(f"open|{START}|{ONE}")},  # an inbox cursor
        {"limit": 0},
    ],
    ids=["both", "empty-cursor-and-after", "empty-after", "tampered", "inbox-cursor", "limit-0"],
)
async def test_bad_thread_paging_is_422(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    params: dict[str, str],
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    await write(db_session, chat, world.pro, 1, team=False)
    cursor = (await thread(db_client, team.lucia, chat.id)).json()["newest_cursor"]

    params = {key: cursor if value == "CURSOR" else value for key, value in params.items()}
    response = await thread(db_client, team.lucia, chat.id, **params)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


# --- The read position -----------------------------------------------------------------------


async def test_a_read_moves_only_the_callers_own_position_and_only_forward(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    first = await write(db_session, chat, world.pro, 1, team=False)
    reply = await write(db_session, chat, team.lucia, 2, team=True)
    third = await write(db_session, chat, world.pro, 3, team=False)
    fourth = await write(db_session, chat, world.pro, 4, team=False)

    moved = await read_up_to(db_client, team.lucia, chat.id, third.id)
    assert (moved.status_code, moved.json()) == (200, {"unread_count": 1})
    assert moved.headers["Cache-Control"] == "no-store"
    back = await read_up_to(db_client, team.lucia, chat.id, first.id)
    again = await read_up_to(db_client, team.lucia, chat.id, third.id)
    assert (back.json(), again.json()) == ({"unread_count": 1}, {"unread_count": 1})
    assert await markers(db_session) == {(chat.id, team.lucia.id, third.id)}
    # Another agent's count and position stay as they were.
    assert unread_of(await inbox(db_client, team.tomas, "open")) == {str(chat.id): 3}

    done = await read_up_to(db_client, team.lucia, chat.id, fourth.id)
    by_admin = await read_up_to(db_client, team.rosa, chat.id, reply.id)
    assert (done.json(), by_admin.json()) == ({"unread_count": 0}, {"unread_count": 2})
    assert await markers(db_session) == {
        (chat.id, team.lucia.id, fourth.id),
        (chat.id, team.rosa.id, reply.id),
    }


async def test_a_closed_chat_can_be_marked_read(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    done = await chat_of(
        db_session, world.pro, CLOSED, at=at(0), agent=team.lucia, closed=at(9), closer=team.rosa
    )
    last = await write(db_session, done, world.pro, 1, team=False)

    response = await read_up_to(db_client, team.tomas, done.id, last.id)

    assert (response.status_code, response.json()) == (200, {"unread_count": 0})
    assert await markers(db_session) == {(done.id, team.tomas.id, last.id)}


async def test_a_read_up_to_a_message_of_another_chat_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, team: Team
) -> None:
    at = await clock(db_session)
    mine = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    own = await write(db_session, mine, world.pro, 1, team=False)
    theirs = await chat_of(db_session, world.other_pro, OPEN, at=at(0), agent=team.tomas)
    other = await write(db_session, theirs, world.other_pro, 1, team=False)
    waiting = await chat_of(db_session, world.pro_without_profile, REQUESTED, at=at(0))

    for chat_id, up_to in [(mine.id, other.id), (mine.id, uuid.uuid4()), (waiting.id, own.id)]:
        response = await read_up_to(db_client, team.lucia, chat_id, up_to)
        assert (response.status_code, response.json()) == (422, INVALID_MESSAGE)
    for body in ({}, {"up_to": "x"}, {"up_to": str(own.id), "user_id": str(team.tomas.id)}):
        response = await db_client.post(
            f"{BASE}/{mine.id}/read", json=body, headers=team.lucia.headers
        )
        assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await markers(db_session) == set()


# --- Access ----------------------------------------------------------------------------------


async def call(
    client: httpx.AsyncClient,
    route: str,
    headers: dict[str, str],
    chat_id: uuid.UUID,
    up_to: uuid.UUID,
) -> httpx.Response:
    if route == "inbox":
        return await client.get(BASE, params={"group": "open"}, headers=headers)
    if route == "summary":
        return await client.get(f"{BASE}/summary", headers=headers)
    if route == "thread":
        return await client.get(f"{BASE}/{chat_id}/messages", headers=headers)
    return await client.post(f"{BASE}/{chat_id}/read", json={"up_to": str(up_to)}, headers=headers)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("who", ["pro", "other_pro", "pro_without_profile", "customer"])
async def test_only_the_team_reaches_the_inbox(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    route: str,
    who: str,
) -> None:
    """A pro gets the same 403 for their own chat as for another pro's or an unknown id: the
    role is refused before any chat is looked up."""
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    message = await write(db_session, chat, world.pro, 1, team=False)
    headers = getattr(world, who).headers

    responses = [
        await call(db_client, route, headers, chat_id, message.id)
        for chat_id in (chat.id, uuid.uuid4())
    ]

    for response in responses:
        assert (response.status_code, response.json()) == (403, FORBIDDEN)
        assert response.headers["Cache-Control"] == "no-store"
    assert await markers(db_session) == set()


@pytest.mark.parametrize("who", ["pro", "customer"])
async def test_another_role_is_refused_before_the_request_is_read(
    db_client: httpx.AsyncClient, world: JobWorld, who: str
) -> None:
    """The route refuses the role before it reads the query or the body: a malformed request
    from a pro is the same 403, never a 422 that a staff member would get."""
    headers = getattr(world, who).headers
    chat_id = uuid.uuid4()

    responses = [
        await db_client.get(BASE, params={"group": "bogus"}, headers=headers),
        await db_client.get(BASE, params={"group": "open", "limit": 0}, headers=headers),
        await db_client.get(f"{BASE}/{chat_id}/messages", params={"limit": 0}, headers=headers),
        await db_client.post(f"{BASE}/{chat_id}/read", json={}, headers=headers),
        await db_client.get(f"{BASE}/not-a-uuid/messages", headers=headers),
    ]

    assert [(r.status_code, r.json()) for r in responses] == [(403, FORBIDDEN)] * 5


@pytest.mark.parametrize("route", ROUTES)
async def test_no_token_is_401(db_client: httpx.AsyncClient, route: str) -> None:
    response = await call(db_client, route, {}, uuid.uuid4(), uuid.uuid4())

    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("who", ["agent", "admin"])
async def test_agents_and_admins_reach_every_route_and_an_unknown_chat_is_404(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    route: str,
    who: str,
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    message = await write(db_session, chat, world.pro, 1, team=False)
    headers = getattr(world, who).headers

    found = await call(db_client, route, headers, chat.id, message.id)
    unknown = await call(db_client, route, headers, uuid.uuid4(), message.id)

    assert found.status_code == 200, found.text
    if route in ("thread", "read"):
        assert (unknown.status_code, unknown.json()) == (404, NOT_FOUND)
        assert unknown.headers["Cache-Control"] == "no-store"
    else:
        assert unknown.status_code == 200


@pytest.mark.parametrize("who", ["pro", "customer"])
async def test_the_service_refuses_another_role_whatever_the_route_let_through(
    db_session: AsyncSession, world: JobWorld, team: Team, who: str
) -> None:
    service = SupportChatInboxService(db_session, SupportChatConfig.from_settings(make_settings()))
    account = await account_of(db_session, getattr(world, who))
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    message = await write(db_session, chat, world.pro, 1, team=False)

    with pytest.raises(ForbiddenError):
        await service.inbox(account, OPEN, limit=None, cursor=None)
    with pytest.raises(ForbiddenError):
        await service.summary(account)
    with pytest.raises(ForbiddenError):
        await service.thread(account, chat.id, limit=None, cursor=None, after=None)
    with pytest.raises(ForbiddenError):
        await service.mark_read(account, chat.id, message.id)
    assert await markers(db_session) == set()


# --- Logs, Sentry, audit ---------------------------------------------------------------------


async def test_logs_carry_ids_only_and_nothing_is_audited(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    caplog: pytest.LogCaptureFixture,
) -> None:
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    for i in range(3):
        await chat_of(db_session, (await pros(db_session, 1))[0], REQUESTED, at=at(i))
    message = await write(db_session, chat, world.pro, 1, team=False)
    await write(db_session, chat, team.lucia, 2, team=True)
    audited = await db_session.scalar(select(func.count()).select_from(AuditLog))

    with caplog.at_level(logging.DEBUG):
        listed = await inbox(db_client, team.lucia, "requested", limit=1)
        cursor = listed.json()["next_cursor"]
        paged = await inbox(db_client, team.lucia, "requested", cursor=cursor)
        tampered = await inbox(db_client, team.lucia, "requested", cursor=SENTINEL)
        counted = await db_client.get(f"{BASE}/summary", headers=team.lucia.headers)
        first = await thread(db_client, team.lucia, chat.id, limit=1)
        newest = first.json()["newest_cursor"]
        polled = await thread(db_client, team.lucia, chat.id, after=newest)
        marked = await read_up_to(db_client, team.lucia, chat.id, message.id)

    responses = (listed, paged, tampered, counted, first, polled, marked)
    assert [r.status_code for r in responses] == [200, 200, 422, 200, 200, 200, 200]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    assert str(chat.id) in logs  # the request log names the path
    for leak in (*TEXT_LEAKS, cursor, newest, "María", "Lucía", "Pérez"):
        assert leak not in logs
    assert await db_session.scalar(select(func.count()).select_from(AuditLog)) == audited


@pytest.mark.parametrize("route", ["inbox", "thread"])
async def test_a_failure_sends_no_text_or_position_to_sentry_or_the_logs(
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    sentry_transport: MemoryTransport,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    route: str,
) -> None:
    app = _app(make_settings(sentry_dsn=TEST_DSN), db_session)
    at = await clock(db_session)
    chat = await chat_of(db_session, world.pro, OPEN, at=at(0), agent=team.lucia)
    await write(db_session, chat, world.pro, 1, team=False)
    async with _client(app) as client:
        listed = (await inbox(client, team.lucia, "open")).json()
        polled = (await thread(client, team.lucia, chat.id)).json()
    position = b64(f"open|{listed['items'][0]['last_message_at']}|{chat.id}")
    since = polled["newest_cursor"]

    async def fail(*args: object, **kwargs: object) -> Any:
        raise RuntimeError("probe failure")

    monkeypatch.setattr(SupportChatRepository, "page_of_status", fail)
    monkeypatch.setattr(SupportChatRepository, "messages_after", fail)
    with caplog.at_level(logging.DEBUG):
        async with _client(app) as client:
            if route == "inbox":
                response = await inbox(client, team.lucia, "open", cursor=position)
            else:
                response = await thread(client, team.lucia, chat.id, after=since)
    sentry_sdk.flush()

    assert response.status_code == 500
    payloads = _payloads(sentry_transport)
    assert any('"exception"' in p for p in payloads), "no event was captured"
    wire = "\n".join(payloads)
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    for leak in (*TEXT_LEAKS, position, since):
        assert leak not in response.text
        assert leak not in wire
        assert leak not in logs
