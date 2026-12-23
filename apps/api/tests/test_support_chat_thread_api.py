"""The live support chat's thread, the pro's side (#734): GET /v1/support/chats/{id}/messages
(the chat and its messages, paged back with `cursor` and polled forward with `after`), POST
/v1/support/chats/{id}/messages (a message while the chat is open) and POST
/v1/support/chats/{id}/read (the read position, forward only). The races on real commits are
in tests/test_support_chat_thread_races.py."""

import base64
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
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ForbiddenError
from app.modules.support_chat.errors import InvalidSupportChatInputError
from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatRead
from app.modules.support_chat.repository import SupportChatRepository
from app.modules.support_chat.schemas import SupportChatMessageIn
from app.modules.support_chat.service import SupportChatConfig, SupportChatService
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus
from app.observability import JsonFormatter
from tests.conftest import make_settings, quiet_support_chat_notifier
from tests.job_world import JobWorld, Party
from tests.test_chat_originals import _app, _client
from tests.test_chat_receipts import writes
from tests.test_quote_list_api import counted_statements
from tests.test_sentry_scrubbing import TEST_DSN, MemoryTransport, _payloads, sentry_transport
from tests.test_support_chat_api import (
    BASE,
    BODY,
    CLOSED,
    FORBIDDEN,
    ITEM_KEYS,
    NOW,
    OPEN,
    RATE_LIMITED,
    REQUESTED,
    SENTINEL,
    SUBJECT,
    TEXT_LEAKS,
    THEIRS,
    VALIDATION_ERROR,
    account_of,
    database_now,
    limited_app,
    mark,
    rows,
    say,
    seed,
    world,
)

__all__ = ["sentry_transport", "world"]  # fixtures, used by name

HOUR = timedelta(hours=1)
TYPED: Final = f"Still no payout {SENTINEL}"  # what the pro writes
NOT_FOUND = {"error": {"code": "not_found", "message": "Resource not found."}}
NOT_ACCEPTED = {
    "error": {
        "code": "support_chat_not_accepted",
        "message": "The team has not accepted this conversation yet.",
    }
}
CHAT_CLOSED = {"error": {"code": "support_chat_closed", "message": "This conversation is closed."}}
INVALID_MESSAGE = {
    "error": {"code": "invalid_message", "message": "The message is not in this conversation."}
}
THREAD_KEYS = {"chat", "items", "next_cursor", "newest_cursor", "more_after", "unread_count"}
MESSAGE_KEYS = {"id", "sender", "body", "created_at"}
ROUTES = ["thread", "send", "read"]


def messages_url(chat_id: uuid.UUID) -> str:
    return f"{BASE}/{chat_id}/messages"


def read_url(chat_id: uuid.UUID) -> str:
    return f"{BASE}/{chat_id}/read"


def encoded(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def position(message: SupportChatMessage) -> str:
    """A message's position as the API writes it (`newest_cursor`, `next_cursor`)."""
    return encoded(f"{message.created_at.isoformat()}|{message.id}")


async def say_at(
    session: AsyncSession,
    chat: SupportChat,
    sender: Party,
    at: datetime,
    *,
    team: bool,
    message_id: uuid.UUID | None = None,
) -> SupportChatMessage:
    message = SupportChatMessage(
        id=message_id or uuid.uuid4(),
        chat_id=chat.id,
        sender_id=sender.id,
        from_staff=team,
        body=BODY,
        created_at=at,
    )
    session.add(message)
    await session.flush()
    return message


def ordered_ids(count: int) -> list[uuid.UUID]:
    """`count` fresh ids in increasing order (Postgres compares a uuid's bytes)."""
    base = uuid.uuid4().int & ~0xFFFF
    return [uuid.UUID(int=base + n) for n in range(1, count + 1)]


async def open_chat(
    session: AsyncSession, world: JobWorld, age: timedelta = 2 * HOUR
) -> SupportChat:
    return await seed(session, world.pro, OPEN, age=age, agent=world.agent)


async def messages(session: AsyncSession, chat: SupportChat) -> list[SupportChatMessage]:
    statement = (
        select(SupportChatMessage)
        .where(SupportChatMessage.chat_id == chat.id)
        .order_by(SupportChatMessage.created_at, SupportChatMessage.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def markers(session: AsyncSession) -> dict[tuple[uuid.UUID, uuid.UUID], uuid.UUID]:
    """Every read marker: (chat, reader) to the message it is at."""
    found = await session.execute(
        select(
            SupportChatRead.chat_id, SupportChatRead.user_id, SupportChatRead.last_read_message_id
        ).execution_options(populate_existing=True)
    )
    return {(chat_id, user_id): message_id for chat_id, user_id, message_id in found}


def item_ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    assert set(response.json()) == THREAD_KEYS
    return [item["id"] for item in response.json()["items"]]


async def send(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, body: object = TYPED
) -> httpx.Response:
    return await client.post(messages_url(chat_id), json={"body": body}, headers=party.headers)


async def read_up_to(
    client: httpx.AsyncClient, party: Party, chat_id: uuid.UUID, message_id: uuid.UUID
) -> httpx.Response:
    return await client.post(
        read_url(chat_id), json={"up_to": str(message_id)}, headers=party.headers
    )


async def call(
    client: httpx.AsyncClient,
    route: str,
    headers: dict[str, str],
    chat_id: uuid.UUID,
    message_id: uuid.UUID,
) -> httpx.Response:
    if route == "thread":
        return await client.get(messages_url(chat_id), headers=headers)
    if route == "send":
        return await client.post(messages_url(chat_id), json={"body": TYPED}, headers=headers)
    return await client.post(read_url(chat_id), json={"up_to": str(message_id)}, headers=headers)


# --- The thread ------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["pro", "pro_without_profile"])
async def test_the_thread_is_the_chat_and_its_messages_newest_first(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    party: Party = getattr(world, who)
    chat = await seed(db_session, party, OPEN, age=2 * HOUR, agent=world.agent)
    first = await say(db_session, chat, world.agent, 1, team=True)
    mine = await say(db_session, chat, party, 2, team=False)
    answer = await say(db_session, chat, world.agent, 3, team=True)
    later = await say(db_session, chat, world.agent, 4, team=True)
    await mark(db_session, chat, party, first)
    # The agent's own marker says nothing about the pro's unread messages.
    await mark(db_session, chat, world.agent, later)
    before = await markers(db_session)

    response = await db_client.get(messages_url(chat.id), headers=party.headers)
    listed = await db_client.get(BASE, headers=party.headers)

    assert item_ids(response) == [str(m.id) for m in (later, answer, mine, first)]
    assert response.headers["Cache-Control"] == "no-store"
    page = response.json()
    # Named by its side only: never a user id, never who on the team wrote it.
    assert [item["sender"] for item in page["items"]] == ["team", "team", "me", "team"]
    assert all(set(item) == MESSAGE_KEYS and item["body"] == BODY for item in page["items"])
    assert set(page["chat"]) == ITEM_KEYS
    assert (page["chat"]["id"], page["chat"]["status"], page["chat"]["subject"]) == (
        str(chat.id),
        "open",
        SUBJECT,
    )
    # The team's messages after the pro's own marker, never the pro's own: as in the list.
    assert (page["unread_count"], page["chat"]["unread_count"]) == (2, 2)
    assert [item["unread_count"] for item in listed.json()["items"]] == [2]
    assert (page["next_cursor"], page["newest_cursor"], page["more_after"]) == (
        None,
        position(later),
        False,
    )
    # Reading moves no marker: POST .../read does.
    assert await markers(db_session) == before


async def test_cursor_pages_back_through_ties_without_gaps(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    # No index for the rest of this test's transaction: the order comes from the ORDER BY
    # alone, not from the last key of the index on (chat_id, created_at, id).
    for planner_setting in ("enable_indexscan", "enable_indexonlyscan", "enable_bitmapscan"):
        await db_session.execute(text(f"SET LOCAL {planner_setting} = off"))
    at = chat.created_at + timedelta(minutes=1)
    oldest = await say_at(db_session, chat, world.agent, at - timedelta(seconds=1), team=True)
    # Four at one instant, stored out of id order: the id orders them.
    first, second, third, fourth = ordered_ids(4)
    tied = [
        await say_at(db_session, chat, sender, at, team=sender is world.agent, message_id=id_)
        for sender, id_ in zip(
            (world.agent, world.pro, world.agent, world.pro),
            (second, fourth, first, third),
            strict=True,
        )
    ]
    newest = await say_at(db_session, chat, world.agent, at + timedelta(seconds=1), team=True)
    expected = [str(m.id) for m in (newest, *sorted(tied, key=lambda m: m.id, reverse=True))]
    expected.append(str(oldest.id))

    seen: list[str] = []
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while len(pages) < 10:
        params: dict[str, Any] = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        response = await db_client.get(
            messages_url(chat.id), params=params, headers=world.pro.headers
        )
        seen += item_ids(response)
        pages.append(response.json())
        cursor = response.json()["next_cursor"]
        if cursor is None:
            break

    assert seen == expected
    # Exactly a page left: the last page says so with no cursor.
    assert len(pages) == 3
    # newest_cursor only on the first page: an older page is no position to poll from.
    assert [page["newest_cursor"] for page in pages] == [position(newest), None, None]
    assert not any(page["more_after"] for page in pages)


async def test_a_chat_reads_in_every_status(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    requested = await seed(db_session, world.pro, REQUESTED, age=3 * HOUR)
    closed = await seed(db_session, world.pro, CLOSED, age=4 * HOUR, agent=world.agent)
    said = await say(db_session, closed, world.agent, 1, team=True)

    waiting = await db_client.get(messages_url(requested.id), headers=world.pro.headers)
    old = await db_client.get(messages_url(closed.id), headers=world.pro.headers)

    # The waiting screen: the chat's status and no messages.
    assert item_ids(waiting) == []
    assert (
        waiting.json()["chat"]["status"],
        waiting.json()["newest_cursor"],
        waiting.json()["unread_count"],
    ) == ("requested", None, 0)
    assert item_ids(old) == [str(said.id)]
    assert (old.json()["chat"]["status"], old.json()["unread_count"]) == ("closed", 1)


async def test_the_page_size_is_capped_and_a_bad_limit_refused(
    db_session: AsyncSession, world: JobWorld
) -> None:
    app = _app(make_settings(request_list_default_limit=2, request_list_max_limit=3), db_session)
    chat = await open_chat(db_session, world)
    said = [await say(db_session, chat, world.agent, minute, team=True) for minute in range(1, 7)]
    url, headers = messages_url(chat.id), world.pro.headers

    async with _client(app) as client:
        default = await client.get(url, headers=headers)
        capped = await client.get(url, params={"limit": 100}, headers=headers)
        polled = await client.get(
            url, params={"limit": 100, "after": position(said[0])}, headers=headers
        )
        refused = [
            await client.get(url, params={"limit": limit}, headers=headers)
            for limit in (0, -1, "many")
        ]

    assert len(item_ids(default)) == 2
    assert len(item_ids(capped)) == 3
    assert item_ids(polled) == [str(m.id) for m in said[3:0:-1]]
    assert polled.json()["more_after"] is True
    assert [(r.status_code, r.json()) for r in refused] == [(422, VALIDATION_ERROR)] * 3


# --- The poll (`after`) ----------------------------------------------------------------------


async def test_after_returns_only_what_came_since_newest_first(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    await say(db_session, chat, world.agent, 1, team=True)
    second = await say(db_session, chat, world.pro, 2, team=False)
    url, headers = messages_url(chat.id), world.pro.headers
    since = (await db_client.get(url, headers=headers)).json()["newest_cursor"]
    assert since == position(second)
    new = [await say(db_session, chat, world.agent, minute, team=True) for minute in (3, 4)]

    polled = await db_client.get(url, params={"after": since}, headers=headers)

    assert item_ids(polled) == [str(new[1].id), str(new[0].id)]
    page = polled.json()
    assert (page["newest_cursor"], page["more_after"], page["next_cursor"]) == (
        position(new[1]),
        False,
        None,
    )
    assert (page["chat"]["id"], page["unread_count"]) == (str(chat.id), 3)


async def test_after_pages_forward_without_gaps_through_ties(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    at = chat.created_at + timedelta(minutes=1)
    before_id, start_id, after_id = ordered_ids(3)
    # At the position's own instant: a smaller id is before it, a greater one after it.
    await say_at(db_session, chat, world.agent, at, team=True, message_id=before_id)
    start = await say_at(db_session, chat, world.pro, at, team=False, message_id=start_id)
    tied_after = await say_at(db_session, chat, world.agent, at, team=True, message_id=after_id)
    later = [
        await say_at(db_session, chat, world.agent, at + timedelta(seconds=n), team=True)
        for n in range(1, 5)
    ]

    collected: list[str] = []
    pages: list[dict[str, Any]] = []
    since = position(start)
    while len(pages) < 10:
        response = await db_client.get(
            messages_url(chat.id),
            params={"after": since, "limit": 2},
            headers=world.pro.headers,
        )
        collected += item_ids(response)[::-1]
        pages.append(response.json())
        since = response.json()["newest_cursor"]
        if not response.json()["more_after"]:
            break

    assert collected == [str(m.id) for m in (tied_after, *later)]
    # The oldest page-size first, then the next: more_after until the last.
    assert [page["more_after"] for page in pages] == [True, True, False]
    assert [page["newest_cursor"] for page in pages] == [
        position(later[0]),
        position(later[2]),
        position(later[3]),
    ]
    assert all(page["next_cursor"] is None for page in pages)


async def test_an_empty_poll_answers_its_position_writes_nothing_and_costs_the_same(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    counts: list[int] = []
    for total in (1, 30):
        start = len(await messages(db_session, chat))
        for minute in range(start + 1, total + 1):
            await say(db_session, chat, world.agent, minute, team=True)
        since = position((await messages(db_session, chat))[-1])
        db_session.expunge_all()  # nothing served from the identity map
        with counted_statements(db_session) as statements:
            response = await db_client.get(
                messages_url(chat.id), params={"after": since}, headers=world.pro.headers
            )
        assert item_ids(response) == []
        page = response.json()
        assert (page["newest_cursor"], page["more_after"], page["next_cursor"]) == (
            since,
            False,
            None,
        )
        assert page["unread_count"] == total
        assert writes(statements) == []
        # The chat, the page and the count, whatever the thread's length.
        assert sum("support_chat" in statement for statement in statements) == 3
        counts.append(len(statements))
    assert counts[0] == counts[1]


async def test_a_cursor_with_after_or_an_empty_after_is_refused(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    said = await say(db_session, chat, world.agent, 1, team=True)
    valid = position(said)
    url, headers = messages_url(chat.id), world.pro.headers

    refused = [
        await db_client.get(url, params=params, headers=headers)
        for params in (
            {"after": valid, "cursor": valid},
            {"after": valid, "cursor": ""},
            {"after": "", "cursor": valid},
            {"after": ""},
        )
    ]
    # An empty cursor alone still asks for the first page.
    first = await db_client.get(url, params={"cursor": ""}, headers=headers)

    assert [(r.status_code, r.json()) for r in refused] == [(422, VALIDATION_ERROR)] * 4
    assert item_ids(first) == [str(said.id)]
    assert first.json()["newest_cursor"] == valid


TAMPERED = {
    "garbage": "!!!not-base64!!!",
    "no_separator": encoded("2026-01-01T00:00:00+00:00"),
    "two_separators": encoded(f"2026-01-01T00:00:00+00:00|{uuid.UUID(int=1)}|x"),
    "bad_id": encoded("2026-01-01T00:00:00+00:00|not-a-uuid"),
    "naive_time": encoded(f"2026-01-01T00:00:00|{uuid.UUID(int=1)}"),
    "bad_time": encoded(f"yesterday|{uuid.UUID(int=1)}"),
    "out_of_range": encoded(f"9999-12-31T23:59:59-23:00|{uuid.UUID(int=1)}"),
    "too_long": "A" * 201,
}


@pytest.mark.parametrize("param", ["cursor", "after"])
@pytest.mark.parametrize("value", list(TAMPERED.values()), ids=list(TAMPERED))
async def test_a_tampered_position_is_a_validation_error(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, param: str, value: str
) -> None:
    chat = await open_chat(db_session, world)
    await say(db_session, chat, world.agent, 1, team=True)

    response = await db_client.get(
        messages_url(chat.id), params={param: value}, headers=world.pro.headers
    )

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


async def test_a_position_from_another_chat_only_positions_this_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    mine = await open_chat(db_session, world)
    old = await seed(db_session, world.pro, CLOSED, age=5 * HOUR, agent=world.agent)
    theirs = await seed(
        db_session, world.other_pro, OPEN, age=3 * HOUR, agent=world.agent, subject=THEIRS
    )
    in_mine = [await say(db_session, mine, world.agent, minute, team=True) for minute in (1, 2)]
    in_old = await say(db_session, old, world.agent, 1, team=True)
    theirs_older = await say(db_session, theirs, world.agent, 1, team=True)
    theirs_newer = await say(db_session, theirs, world.agent, 150, team=True)
    url, headers = messages_url(mine.id), world.pro.headers
    expected = [str(in_mine[1].id), str(in_mine[0].id)]

    for params in (
        {"after": position(in_old)},
        {"after": position(theirs_older)},
        {"cursor": position(theirs_newer)},
    ):
        response = await db_client.get(url, params=params, headers=headers)
        assert item_ids(response) == expected, params
        assert response.json()["chat"]["id"] == str(mine.id)


# --- Whose chat ------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
async def test_another_pros_chat_is_the_same_404_as_an_unknown_id(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, route: str
) -> None:
    """The other pro's marker and message planted in the chat give them nothing: only the
    chat's owner says whose it is (N2)."""
    chat = await open_chat(db_session, world)
    team = await say(db_session, chat, world.agent, 1, team=True)
    planted = await say(db_session, chat, world.other_pro, 2, team=False)
    await mark(db_session, chat, world.other_pro, team)
    before = ([m.id for m in await messages(db_session, chat)], await markers(db_session))
    last_message_at = chat.last_message_at

    theirs = await call(db_client, route, world.other_pro.headers, chat.id, planted.id)
    unknown = await call(db_client, route, world.other_pro.headers, uuid.uuid4(), planted.id)
    mine_unknown = await call(db_client, route, world.pro.headers, uuid.uuid4(), team.id)

    for response in (theirs, unknown, mine_unknown):
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
        assert response.headers["Cache-Control"] == "no-store"
    assert ([m.id for m in await messages(db_session, chat)], await markers(db_session)) == before
    [row] = await rows(db_session)
    assert row.last_message_at == last_message_at
    # The chat is there: its owner is answered.
    owner = await call(db_client, route, world.pro.headers, chat.id, team.id)
    assert owner.status_code == (201 if route == "send" else 200), owner.text


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("who", ["customer", "agent", "admin"])
async def test_other_roles_are_refused(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, route: str, who: str
) -> None:
    """The agent is the one assigned to this very chat: the pro's routes still refuse them."""
    chat = await open_chat(db_session, world)
    team = await say(db_session, chat, world.agent, 1, team=True)
    before = ([m.id for m in await messages(db_session, chat)], await markers(db_session))

    response = await call(db_client, route, getattr(world, who).headers, chat.id, team.id)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert ([m.id for m in await messages(db_session, chat)], await markers(db_session)) == before


@pytest.mark.parametrize("who", ["customer", "agent", "admin"])
async def test_the_service_refuses_other_roles_too(
    db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    """The routes refuse them first (ProUser); the service refuses them as well, whatever
    calls it next."""
    chat = await open_chat(db_session, world)
    team = await say(db_session, chat, world.agent, 1, team=True)
    service = SupportChatService(
        db_session, SupportChatConfig.from_settings(make_settings()), quiet_support_chat_notifier()
    )
    caller = await account_of(db_session, getattr(world, who))

    with pytest.raises(ForbiddenError):
        await service.thread(caller, chat.id, limit=None, cursor=None, after=None)
    with pytest.raises(ForbiddenError):
        await service.send(caller, chat.id, SupportChatMessageIn(body=TYPED))
    with pytest.raises(ForbiddenError):
        await service.mark_read(caller, chat.id, team.id)

    assert ([m.id for m in await messages(db_session, chat)], await markers(db_session)) == (
        [team.id],
        {},
    )


@pytest.mark.parametrize("route", ROUTES)
async def test_no_token_is_a_401(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, route: str
) -> None:
    chat = await open_chat(db_session, world)
    team = await say(db_session, chat, world.agent, 1, team=True)

    response = await call(db_client, route, {}, chat.id, team.id)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
    assert [m.id for m in await messages(db_session, chat)] == [team.id]


# --- A message -------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["pro", "pro_without_profile"])
async def test_a_pro_writes_in_their_open_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    party: Party = getattr(world, who)
    chat = await seed(db_session, party, OPEN, age=2 * HOUR, agent=world.agent)
    await say(db_session, chat, world.agent, 1, team=True)
    previous = chat.last_message_at
    assert previous is not None
    started = await database_now(db_session)  # this test's transaction began then

    response = await send(db_client, party, chat.id, f"  {TYPED}\n ")

    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    answer = response.json()
    assert set(answer) == MESSAGE_KEYS
    assert (answer["sender"], answer["body"]) == ("me", TYPED)
    [_, stored] = await messages(db_session, chat)
    assert (str(stored.id), stored.sender_id, stored.from_staff, stored.body) == (
        answer["id"],
        party.id,
        False,
        TYPED,
    )
    assert datetime.fromisoformat(answer["created_at"]) == stored.created_at
    # The database clock when it was written, not the transaction's start; the chat's
    # last_message_at takes the same value.
    assert stored.created_at > started
    [row] = await rows(db_session)
    assert row.last_message_at == stored.created_at
    assert stored.created_at > previous
    # The thread shows it first, as the pro's; the pro's own message is never unread.
    thread = await db_client.get(messages_url(chat.id), headers=party.headers)
    assert item_ids(thread)[0] == answer["id"]
    assert (thread.json()["items"][0]["sender"], thread.json()["unread_count"]) == ("me", 1)


@pytest.mark.parametrize(
    ("status", "answered", "expected"),
    [(REQUESTED, False, NOT_ACCEPTED), (CLOSED, True, CHAT_CLOSED), (CLOSED, False, CHAT_CLOSED)],
    ids=["requested", "closed", "closed-unanswered"],
)
async def test_a_message_waits_for_the_team_and_ends_with_the_close(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    status: Any,
    answered: bool,
    expected: dict[str, Any],
) -> None:
    chat = await seed(
        db_session, world.pro, status, age=2 * HOUR, agent=world.agent if answered else None
    )
    last_message_at = chat.last_message_at

    response = await send(db_client, world.pro, chat.id)

    assert (response.status_code, response.json()) == (409, expected)
    assert await messages(db_session, chat) == []
    [row] = await rows(db_session)
    assert (row.status, row.last_message_at) == (status, last_message_at)


@pytest.mark.parametrize(
    "data",
    [
        {"body": ""},
        {"body": " \n\t "},
        {"body": "x" * 2001},
        {"body": " " + "x" * 2001},
        {"body": "a\x00b"},
        {"body": 5},
        {"body": None},
        {},
        {"body": "Hi", "from_staff": True},
        {"body": "Hi", "sender": "team"},
    ],
    ids=[
        "empty",
        "blank",
        "too-long",
        "too-long-trimmed",
        "nul",
        "number",
        "null",
        "missing",
        "from-staff",
        "sender",
    ],
)
async def test_a_bad_body_is_refused_and_nothing_written(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, data: dict[str, Any]
) -> None:
    chat = await open_chat(db_session, world)

    response = await db_client.post(messages_url(chat.id), json=data, headers=world.pro.headers)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await messages(db_session, chat) == []


async def test_a_body_of_2000_characters_once_trimmed_is_stored(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)

    response = await send(db_client, world.pro, chat.id, "\n " + "x" * 2000 + " ")

    assert response.status_code == 201, response.text
    [stored] = await messages(db_session, chat)
    assert stored.body == "x" * 2000


@pytest.mark.parametrize("body", ["", " \n "], ids=["empty", "blank"])
async def test_a_body_the_database_refuses_is_a_422_not_a_500(
    db_session: AsyncSession, world: JobWorld, body: str
) -> None:
    """The schema trims and bounds a body first. Should one it lets through still be blank to
    Postgres (whose whitespace is the database locale's), the CHECK's refusal is the same
    validation error, and the request's transaction goes on."""
    chat = await open_chat(db_session, world)
    service = SupportChatService(
        db_session, SupportChatConfig.from_settings(make_settings()), quiet_support_chat_notifier()
    )
    pro = await account_of(db_session, world.pro)

    with pytest.raises(InvalidSupportChatInputError):
        await service.send(pro, chat.id, SupportChatMessageIn.model_construct(body=body))

    assert await messages(db_session, chat) == []
    sent = await service.send(pro, chat.id, SupportChatMessageIn(body=TYPED))
    assert [m.id for m in await messages(db_session, chat)] == [sent.id]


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
async def test_an_account_that_stopped_being_an_active_pro_writes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
) -> None:
    """The request was authenticated as an active pro; by the time the send reads the
    account under its lock, it is one no more. Nothing is written."""
    chat = await open_chat(db_session, world)
    read_under_lock = UserService.get_current_key_shared

    async def changed_meanwhile(self: UserService, user_id: uuid.UUID) -> UserAccount | None:
        await db_session.execute(update(User).where(User.id == user_id).values(**change))
        return await read_under_lock(self, user_id)

    monkeypatch.setattr(UserService, "get_current_key_shared", changed_meanwhile)

    response = await send(db_client, world.pro, chat.id)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await messages(db_session, chat) == []


async def test_a_send_locks_the_account_then_the_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """The account deletion's order: its row FOR KEY SHARE (the weakest lock, which only the
    deletion's FOR UPDATE waits for), then the chat's FOR NO KEY UPDATE, found by its owner,
    then the insert."""
    chat = await open_chat(db_session, world)

    with counted_statements(db_session) as statements:
        response = await send(db_client, world.pro, chat.id)

    assert response.status_code == 201, response.text
    account = [
        n
        for n, s in enumerate(statements)
        if "FROM users" in s and s.rstrip().endswith("FOR KEY SHARE")
    ]
    locked = [
        n
        for n, s in enumerate(statements)
        if "FROM support_chats" in s and s.rstrip().endswith("FOR NO KEY UPDATE")
    ]
    inserted = [
        n for n, s in enumerate(statements) if s.lstrip().startswith("INSERT INTO support_chat_")
    ]
    assert (len(account), len(locked), len(inserted)) == (1, 1, 1)
    assert account[0] < locked[0] < inserted[0]
    assert "pro_user_id" in statements[locked[0]]
    stronger = ("FOR UPDATE", "FOR SHARE", "FOR NO KEY UPDATE")
    assert not [s for s in statements if "FROM users" in s and s.rstrip().endswith(stronger)]


async def test_the_account_lock_reads_the_row_as_last_committed(
    db_session: AsyncSession, world: JobWorld
) -> None:
    """The account may already sit in the session, loaded before the lock: the locked read
    still answers the row as last committed, never that earlier copy."""
    # Held here: the session keeps an object only while something references it.
    held = await db_session.get(User, world.pro.id)
    assert held is not None
    assert held.status is UserStatus.ACTIVE
    # Behind the session's back: the copy it holds stays active.
    await db_session.execute(
        text("UPDATE users SET status = 'suspended' WHERE id = :id"), {"id": world.pro.id}
    )

    locked = await UserService(db_session).get_current_key_shared(world.pro.id)

    assert locked is not None
    assert (locked.status, held.status) == (UserStatus.SUSPENDED, UserStatus.SUSPENDED)


# --- The rate limit --------------------------------------------------------------------------


async def test_messages_are_rate_limited_per_user_per_chat(
    db_session: AsyncSession, world: JobWorld
) -> None:
    app, limiter = limited_app(
        db_session,
        support_chat_message_rate_limit=3,
        support_chat_message_rate_window_seconds=60,
    )
    mine = await open_chat(db_session, world)
    old = await seed(db_session, world.pro, CLOSED, age=5 * HOUR, agent=world.agent)
    theirs = await seed(
        db_session, world.other_pro, OPEN, age=2 * HOUR, agent=world.agent, subject=THEIRS
    )
    team = await say(db_session, mine, world.agent, 1, team=True)

    async with _client(app) as client:
        # A body the JSON parser refuses never reaches the route: it spends no slot.
        unparsed = await client.post(
            messages_url(mine.id),
            content=b'{"body": ',
            headers={**world.pro.headers, "Content-Type": "application/json"},
        )
        # A refused attempt counts: the limit bounds the attempts, not the messages.
        statuses = [
            (await send(client, world.pro, mine.id, "")).status_code,
            (await send(client, world.pro, mine.id)).status_code,
            (await send(client, world.pro, mine.id)).status_code,
        ]
        limited = await send(client, world.pro, mine.id)
        other_chat = await send(client, world.pro, old.id)
        other_pro = await send(client, world.other_pro, theirs.id)
        poking = await send(client, world.other_pro, mine.id)
        reading = await client.get(messages_url(mine.id), headers=world.pro.headers)
        marking = await read_up_to(client, world.pro, mine.id, team.id)
        customer = await send(client, world.customer, mine.id)

    assert (unparsed.status_code, unparsed.json()) == (422, VALIDATION_ERROR)
    assert statuses == [422, 201, 201]
    assert (limited.status_code, limited.json()) == (429, RATE_LIMITED)
    assert int(limited.headers["Retry-After"]) > 0
    # Each chat of a user has its own count; reading is not limited.
    assert (other_chat.status_code, other_pro.status_code, poking.status_code) == (409, 201, 404)
    assert (reading.status_code, marking.status_code) == (200, 200)
    # Another role is refused before anything is counted.
    assert customer.status_code == 403
    window = int(NOW // 60)
    assert dict(limiter.counts) == {
        f"support_chat_message:{world.pro.id}:{mine.id}:{window}": 4,
        f"support_chat_message:{world.pro.id}:{old.id}:{window}": 1,
        f"support_chat_message:{world.other_pro.id}:{theirs.id}:{window}": 1,
        f"support_chat_message:{world.other_pro.id}:{mine.id}:{window}": 1,
    }
    assert len(await messages(db_session, mine)) == 3


def test_the_message_limit_is_a_setting_with_its_documented_default() -> None:
    settings = make_settings()

    assert (
        settings.support_chat_message_rate_limit,
        settings.support_chat_message_rate_window_seconds,
    ) == (20, 60)
    example = (Path(__file__).parents[1] / ".env.example").read_text(encoding="utf-8")
    assert "\nSUPPORT_CHAT_MESSAGE_RATE_LIMIT=20\n" in example
    assert "\nSUPPORT_CHAT_MESSAGE_RATE_WINDOW_SECONDS=60\n" in example
    for field in ("support_chat_message_rate_limit", "support_chat_message_rate_window_seconds"):
        with pytest.raises(ValidationError):
            make_settings(**{field: 0})


# --- The read position -----------------------------------------------------------------------


async def test_the_read_position_moves_forward_only(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    first = await say(db_session, chat, world.agent, 1, team=True)
    mine = await say(db_session, chat, world.pro, 2, team=False)
    third = await say(db_session, chat, world.agent, 3, team=True)
    last = await say(db_session, chat, world.agent, 4, team=True)
    # The team's own marker: the pro's reads never move it.
    await mark(db_session, chat, world.agent, first)

    answers: list[int] = []
    for message in (third, first, mine, third, last, last):
        response = await read_up_to(db_client, world.pro, chat.id, message.id)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        assert set(response.json()) == {"unread_count"}
        answers.append(response.json()["unread_count"])

    assert answers == [1, 1, 1, 1, 0, 0]
    assert await markers(db_session) == {
        (chat.id, world.pro.id): last.id,
        (chat.id, world.agent.id): first.id,
    }
    thread = await db_client.get(messages_url(chat.id), headers=world.pro.headers)
    assert thread.json()["unread_count"] == 0


async def test_the_read_position_orders_ties_by_id(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    chat = await open_chat(db_session, world)
    at = chat.created_at + timedelta(minutes=1)
    low_id, high_id = ordered_ids(2)
    low = await say_at(db_session, chat, world.agent, at, team=True, message_id=low_id)
    high = await say_at(db_session, chat, world.agent, at, team=True, message_id=high_id)

    answers = [
        (await read_up_to(db_client, world.pro, chat.id, message.id)).json()["unread_count"]
        for message in (low, high, low)
    ]

    assert answers == [1, 0, 0]
    assert await markers(db_session) == {(chat.id, world.pro.id): high.id}


async def test_a_message_of_another_chat_is_an_invalid_message(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    mine = await open_chat(db_session, world)
    old = await seed(db_session, world.pro, CLOSED, age=5 * HOUR, agent=world.agent)
    theirs = await seed(
        db_session, world.other_pro, OPEN, age=3 * HOUR, agent=world.agent, subject=THEIRS
    )
    in_mine = await say(db_session, mine, world.agent, 1, team=True)
    in_old = await say(db_session, old, world.agent, 1, team=True)
    in_theirs = await say(db_session, theirs, world.agent, 1, team=True)

    for message_id in (in_old.id, in_theirs.id, uuid.uuid4()):
        response = await read_up_to(db_client, world.pro, mine.id, message_id)
        assert (response.status_code, response.json()) == (422, INVALID_MESSAGE)
    for data in (
        {"up_to": "not-a-uuid"},
        {},
        {"up_to": str(in_mine.id), "user_id": str(world.agent.id)},
    ):
        response = await db_client.post(read_url(mine.id), json=data, headers=world.pro.headers)
        assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)

    assert await markers(db_session) == {}


async def test_the_read_position_moves_in_every_status(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    requested = await seed(db_session, world.pro, REQUESTED, age=HOUR)
    closed = await seed(db_session, world.pro, CLOSED, age=5 * HOUR, agent=world.agent)
    said = await say(db_session, closed, world.agent, 1, team=True)

    nothing_yet = await read_up_to(db_client, world.pro, requested.id, said.id)
    done = await read_up_to(db_client, world.pro, closed.id, said.id)

    assert (nothing_yet.status_code, nothing_yet.json()) == (422, INVALID_MESSAGE)
    assert (done.status_code, done.json()) == (200, {"unread_count": 0})
    assert await markers(db_session) == {(closed.id, world.pro.id): said.id}


async def test_the_unread_count_names_the_chats_owner(
    db_session: AsyncSession, world: JobWorld
) -> None:
    """The routes find the chat by its owner first; the count names the owner as well, so a
    caller's id never counts another pro's chat (N2: every statement names the caller)."""
    theirs = await seed(
        db_session, world.other_pro, OPEN, age=2 * HOUR, agent=world.agent, subject=THEIRS
    )
    await say(db_session, theirs, world.agent, 1, team=True)
    chats = SupportChatRepository(db_session)

    assert (
        await chats.unread_in(theirs.id, world.pro.id),
        await chats.unread_in(theirs.id, world.other_pro.id),
    ) == (0, 1)


# --- Logs, Sentry and the contract -----------------------------------------------------------


async def test_logs_carry_ids_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = await open_chat(db_session, world)
    old = await seed(db_session, world.pro, CLOSED, age=5 * HOUR, agent=world.agent)
    team = await say(db_session, chat, world.agent, 1, team=True)
    url, headers = messages_url(chat.id), world.pro.headers

    with caplog.at_level(logging.DEBUG):
        sent = await send(db_client, world.pro, chat.id)
        refused = await send(db_client, world.pro, old.id, f"Too late {SENTINEL}")
        invalid = await send(db_client, world.pro, chat.id, TYPED * 200)
        first = await db_client.get(url, params={"limit": 1}, headers=headers)
        cursor, newest = first.json()["next_cursor"], first.json()["newest_cursor"]
        older = await db_client.get(url, params={"cursor": cursor}, headers=headers)
        polled = await db_client.get(url, params={"after": newest}, headers=headers)
        tampered = await db_client.get(url, params={"after": SENTINEL}, headers=headers)
        marked = await read_up_to(db_client, world.pro, chat.id, team.id)

    responses = (sent, refused, invalid, first, older, polled, tampered, marked)
    assert [r.status_code for r in responses] == [201, 409, 422, 200, 200, 200, 422, 200]
    [written] = [r for r in caplog.records if r.getMessage() == "support_chat_message_sent"]
    assert written.levelno == logging.INFO
    assert (
        written.__dict__["chat_id"],
        written.__dict__["message_id"],
        written.__dict__["user_id"],
        written.__dict__["length"],
    ) == (str(chat.id), sent.json()["id"], str(world.pro.id), len(TYPED))
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    assert sent.json()["id"] in logs
    for leak in (*TEXT_LEAKS, TYPED, "Too late", cursor, newest):
        assert leak not in logs


@pytest.mark.parametrize("route", ["send", "poll"])
async def test_a_failure_sends_no_text_or_position_to_sentry_or_the_logs(
    db_session: AsyncSession,
    world: JobWorld,
    sentry_transport: MemoryTransport,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    route: str,
) -> None:
    app = _app(make_settings(sentry_dsn=TEST_DSN), db_session)
    chat = await open_chat(db_session, world)
    since = position(await say(db_session, chat, world.agent, 1, team=True))

    async def fail(*args: object, **kwargs: object) -> Any:
        raise RuntimeError("probe failure")

    monkeypatch.setattr(SupportChatRepository, "add_message", fail)
    monkeypatch.setattr(SupportChatRepository, "messages_after", fail)
    with caplog.at_level(logging.DEBUG):
        async with _client(app) as client:
            if route == "send":
                response = await send(client, world.pro, chat.id)
            else:
                response = await client.get(
                    messages_url(chat.id), params={"after": since}, headers=world.pro.headers
                )
    sentry_sdk.flush()

    assert response.status_code == 500
    payloads = _payloads(sentry_transport)
    assert any('"exception"' in p for p in payloads), "no event was captured"
    wire = "\n".join(payloads)
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    for leak in (*TEXT_LEAKS, TYPED, since):
        assert leak not in response.text
        assert leak not in wire
        assert leak not in logs


def test_openapi_documents_the_thread_routes(app: FastAPI) -> None:
    schema = app.openapi()
    thread = schema["paths"][f"{BASE}/{{chat_id}}/messages"]
    read = schema["paths"][f"{BASE}/{{chat_id}}/read"]["post"]

    assert {"200", "401", "403", "404", "422"} <= set(thread["get"]["responses"])
    assert {"201", "401", "403", "404", "409", "422", "429"} <= set(thread["post"]["responses"])
    assert {"200", "401", "403", "404", "422"} <= set(read["responses"])
    conflict = thread["post"]["responses"]["409"]["description"]
    assert "support_chat_not_accepted" in conflict
    assert "support_chat_closed" in conflict
    assert "invalid_message" in read["responses"]["422"]["description"]
    assert "Retry-After" in thread["post"]["responses"]["429"]["headers"]
    components = schema["components"]["schemas"]
    body = components["SupportChatMessageIn"]
    assert (set(body["properties"]), body["required"], body["additionalProperties"]) == (
        {"body"},
        ["body"],
        False,
    )
    assert (
        body["properties"]["body"]["minLength"],
        body["properties"]["body"]["maxLength"],
    ) == (1, 2000)
    read_in = components["SupportChatReadIn"]
    assert (set(read_in["properties"]), read_in["required"], read_in["additionalProperties"]) == (
        {"up_to"},
        ["up_to"],
        False,
    )
    assert set(components["SupportChatThread"]["properties"]) == THREAD_KEYS
    assert set(components["SupportChatMessageOut"]["properties"]) == MESSAGE_KEYS
    assert components["SupportChatSender"]["enum"] == ["me", "team"]
    assert set(components["SupportChatReadOut"]["properties"]) == {"unread_count"}
