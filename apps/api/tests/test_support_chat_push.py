"""The pro's push for the team's live chat messages (#737): after every team message commits, the
accept's first one included, one push to the chat's pro (kind `support_chat_message`, fixed words,
the MESSAGES group, opening /support/chats/<id>), unless the pro has the chat open (read its thread
or moved their read marker within CHAT_PRESENCE_SECONDS) or a push for this chat went out to them
within CHAT_PUSH_COOLDOWN_SECONDS. Presence is the job chat's store on its own `support_chat`
prefix, keyed by the chat and the pro. Neither presence nor the queue ever fails the request."""

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Final

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.chat.presence import present_key, pushed_key
from app.modules.notifications import catalog, deep_links
from app.modules.notifications.preferences import KIND_GROUP, PreferenceGroup, group_of_push
from app.modules.support_chat.models import SupportChat, SupportChatMessage
from app.modules.support_chat.notify import PRESENCE_PREFIX, get_support_chat_presence
from app.modules.users.types import UserRole
from app.queue import get_job_queue
from tests.conftest import InMemoryChatPresence
from tests.job_world import JobWorld, Party, _user
from tests.test_chat_push import Push, pushes
from tests.test_requests_api import EVENTS, RecordingQueue
from tests.test_support_chat_api import CLOSED, OPEN, PHONE, SENTINEL, TEXT_LEAKS, say, seed
from tests.test_support_chat_inbox_api import BASE as STAFF
from tests.test_support_chat_inbox_api import Team, team, world

__all__ = ["team", "world"]  # fixtures, used by name

PRO: Final = "/v1/support/chats"
REPLY: Final = f"We found it {SENTINEL}, call {PHONE}"
TITLE: Final = "push.support_chat_message.title"
BODY_KEY: Final = "push.support_chat_message.body"


@pytest.fixture
def presence(app: FastAPI) -> InMemoryChatPresence:
    found = InMemoryChatPresence(presence_seconds=15, cooldown_seconds=60)
    app.dependency_overrides[get_support_chat_presence] = lambda: found
    return found


@pytest.fixture
def queue(app: FastAPI) -> RecordingQueue:
    recorder = RecordingQueue()
    app.dependency_overrides[get_job_queue] = lambda: recorder
    return recorder


def push_of(pro: Party, chat: SupportChat, message_id: str) -> Push:
    return (
        str(pro.id),
        f"support_chat_message:{message_id}",
        TITLE,
        BODY_KEY,
        {},
        f"/support/chats/{chat.id}",
    )


async def accept(client: httpx.AsyncClient, staff: Party, chat: SupportChat) -> str:
    response = await client.post(
        f"{STAFF}/{chat.id}/accept", json={"body": REPLY}, headers=staff.headers
    )
    assert response.status_code == 200, response.text
    message_id: str = response.json()["message"]["id"]
    return message_id


async def write(
    client: httpx.AsyncClient, staff: Party, chat: SupportChat, body: str = REPLY
) -> httpx.Response:
    return await client.post(
        f"{STAFF}/{chat.id}/messages", json={"body": body}, headers=staff.headers
    )


async def team_says(client: httpx.AsyncClient, staff: Party, chat: SupportChat) -> str:
    response = await write(client, staff, chat)
    assert response.status_code == 201, response.text
    message_id: str = response.json()["id"]
    return message_id


async def pro_reads(client: httpx.AsyncClient, pro: Party, chat: SupportChat) -> httpx.Response:
    return await client.get(f"{PRO}/{chat.id}/messages", headers=pro.headers)


async def open_chat(session: AsyncSession, pro: Party, staff: Party) -> SupportChat:
    return await seed(session, pro, OPEN, agent=staff)


def skipped(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, str]]:
    return [
        (r.__dict__["chat_id"], r.__dict__["message_id"], r.__dict__["reason"])
        for r in caplog.records
        if r.message == "support_chat_push_skipped"
    ]


async def test_the_accept_pushes_the_pro_once_opening_the_conversation(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
) -> None:
    chat = await seed(db_session, world.pro)  # requested

    message_id = await accept(db_client, team.lucia, chat)

    assert pushes(queue) == [push_of(world.pro, chat, message_id)]


async def test_each_team_message_pushes_a_pro_who_is_away_with_fixed_words_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)

    first = await team_says(db_client, team.lucia, chat)
    presence.now += 61  # past the cooldown
    second = await team_says(db_client, team.lucia, chat)

    assert pushes(queue) == [push_of(world.pro, chat, first), push_of(world.pro, chat, second)]
    queued = repr(queue.jobs)
    for leak in (*TEXT_LEAKS, REPLY, "Luc"):
        assert leak not in queued


async def test_no_push_while_the_pro_reads_the_chat_and_one_once_they_leave(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)
    assert (await pro_reads(db_client, world.pro, chat)).status_code == 200

    with caplog.at_level(logging.INFO):
        unseen = await team_says(db_client, team.lucia, chat)
    presence.now += 16  # the pro left: their last read is older than the presence
    pushed = await team_says(db_client, team.lucia, chat)

    assert skipped(caplog) == [(str(chat.id), unseen, "present")]
    assert pushes(queue) == [push_of(world.pro, chat, pushed)]


async def test_a_poll_and_the_read_marker_count_as_reading(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)
    message = await say(db_session, chat, team.lucia, 1, team=True)
    page = await pro_reads(db_client, world.pro, chat)
    newest = page.json()["newest_cursor"]

    presence.now += 16
    poll = await db_client.get(
        f"{PRO}/{chat.id}/messages", params={"after": newest}, headers=world.pro.headers
    )
    assert poll.status_code == 200, poll.text
    await team_says(db_client, team.lucia, chat)  # present: the poll
    presence.now += 16
    read = await db_client.post(
        f"{PRO}/{chat.id}/read", json={"up_to": str(message.id)}, headers=world.pro.headers
    )
    assert read.status_code == 200, read.text
    await team_says(db_client, team.lucia, chat)  # present: the marker

    assert pushes(queue) == []


async def test_a_burst_pushes_once_per_cooldown_and_a_read_ends_it(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)

    with caplog.at_level(logging.INFO):
        first = await team_says(db_client, team.lucia, chat)
        cooled = [await team_says(db_client, team.lucia, chat) for _ in range(2)]
    await pro_reads(db_client, world.pro, chat)
    presence.now += 16  # they read, then left: well within the 60 s cooldown of `first`
    after_read = await team_says(db_client, team.lucia, chat)

    assert [reason for *_, reason in skipped(caplog)] == ["cooldown", "cooldown"]
    assert [message for _, message, _ in skipped(caplog)] == cooled
    assert pushes(queue) == [
        push_of(world.pro, chat, first),
        push_of(world.pro, chat, after_read),
    ]


async def test_presence_is_the_pros_own_in_this_chat(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)
    older = await seed(db_session, world.pro, CLOSED)  # another chat of theirs
    stranger = await _user(db_session, UserRole.PRO)
    theirs = await seed(db_session, stranger)

    assert (await pro_reads(db_client, world.pro, older)).status_code == 200
    assert (await pro_reads(db_client, stranger, theirs)).status_code == 200
    assert (await pro_reads(db_client, stranger, chat)).status_code == 404
    staff_read = await db_client.get(f"{STAFF}/{chat.id}/messages", headers=team.lucia.headers)
    assert staff_read.status_code == 200, staff_read.text
    message_id = await team_says(db_client, team.lucia, chat)

    assert pushes(queue) == [push_of(world.pro, chat, message_id)]
    assert set(presence.present) == {(older.id, world.pro.id), (theirs.id, stranger.id)}


async def test_the_pros_own_message_and_refused_actions_push_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)

    mine = await db_client.post(
        f"{PRO}/{chat.id}/messages", json={"body": REPLY}, headers=world.pro.headers
    )
    assert mine.status_code == 201, mine.text
    assert (await write(db_client, team.tomas, chat)).status_code == 403  # not the assignee
    again = await db_client.post(
        f"{STAFF}/{chat.id}/accept", json={"body": REPLY}, headers=team.tomas.headers
    )
    assert again.status_code == 409
    assert (await write(db_client, team.lucia, chat, "   ")).status_code == 422
    closing = await db_client.post(f"{STAFF}/{chat.id}/close", headers=team.lucia.headers)
    assert closing.status_code == 200, closing.text
    assert (await write(db_client, team.lucia, chat)).status_code == 409  # closed

    assert pushes(queue) == []


async def test_a_queue_failure_never_fails_the_message(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = await open_chat(db_session, world.pro, team.lucia)
    queue.failure = RedisError("down")

    with caplog.at_level(logging.INFO):
        message_id = await team_says(db_client, team.lucia, chat)

    stored = await db_session.scalar(
        select(SupportChatMessage).where(SupportChatMessage.id == uuid.UUID(message_id))
    )
    assert stored is not None
    assert [record.message for record in caplog.records].count("push_enqueue_failed") == 1
    for leak in (*TEXT_LEAKS, REPLY):
        assert leak not in caplog.text


@pytest.mark.parametrize("route", ["accept", "write"])
async def test_the_push_is_queued_once_the_message_is_committed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    presence: InMemoryChatPresence,
    queue: RecordingQueue,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    if route == "accept":
        chat = await seed(db_session, world.pro)
    else:
        chat = await open_chat(db_session, world.pro, team.lucia)
    EVENTS.clear()  # RecordingQueue notes these at each enqueue
    commit = AsyncSession.commit

    async def recorded_commit(self: AsyncSession) -> None:
        await commit(self)
        EVENTS.append("commit")

    monkeypatch.setattr(AsyncSession, "commit", recorded_commit)

    if route == "accept":
        await accept(db_client, team.lucia, chat)
    else:
        await team_says(db_client, team.lucia, chat)

    assert queue.before == ["commit"]


def test_the_push_has_fixed_copy_in_the_messages_group() -> None:
    for copy in catalog.CATALOG.values():
        assert catalog.placeholders(copy[TITLE]) == set()
        assert catalog.placeholders(copy[BODY_KEY]) == set()
    assert catalog.CATALOG["en"][BODY_KEY] != catalog.CATALOG["es"][BODY_KEY]
    assert KIND_GROUP["support_chat_message"] is PreferenceGroup.MESSAGES
    assert group_of_push(TITLE) is PreferenceGroup.MESSAGES


def test_the_deep_link_names_one_conversation() -> None:
    chat_id = uuid.uuid4()
    assert deep_links.is_allowed(f"/support/chats/{chat_id}")
    for path in (
        "/support/chats",
        "/support/chats/",
        "/support/chats/not-an-id",
        f"/support/chats/{chat_id}/",
        f"/support/chats/{chat_id}/messages",
        f"/support/chats/{str(chat_id).upper()}",
        f"https://example.com/support/chats/{chat_id}",
    ):
        assert not deep_links.is_allowed(path), path


# --- The Redis presence, as the app builds it --------------------------------------------------


@pytest.fixture
async def redis_client() -> AsyncIterator[Redis]:
    """The real Redis of REDIS_URL."""
    client = Redis.from_url(Settings().redis_url)
    try:
        yield client
    finally:
        await client.aclose()


async def test_the_app_wires_the_redis_presence_on_the_support_chat_prefix(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    queue: RecordingQueue,
    redis_client: Redis,
) -> None:
    """Nothing of the support chat's replaced but Redis: get_support_chat_presence builds the
    job chat's RedisChatPresence on the app's Redis, with the support chat's own prefix."""
    app.dependency_overrides.pop(get_support_chat_presence)  # make_app's in-memory one
    app.state.redis = redis_client
    chat = await open_chat(db_session, world.pro, team.lucia)
    keys = [
        key(prefix, chat.id, world.pro.id)
        for prefix in (PRESENCE_PREFIX, "chat")
        for key in (present_key, pushed_key)
    ]
    try:
        first = await team_says(db_client, team.lucia, chat)
        await team_says(db_client, team.lucia, chat)  # cooled down
        await pro_reads(db_client, world.pro, chat)
        await team_says(db_client, team.lucia, chat)  # present
        present = await redis_client.exists(keys[0])
        job_chat_keys = await redis_client.exists(keys[2], keys[3])
    finally:
        await redis_client.delete(*keys)

    assert PRESENCE_PREFIX == "support_chat"
    assert pushes(queue) == [push_of(world.pro, chat, first)]
    assert (present, job_chat_keys) == (1, 0)


@pytest.mark.parametrize("where", ["hung", "refused"])
async def test_a_presence_that_cannot_tell_still_sends_the_message_and_its_push(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    team: Team,
    queue: RecordingQueue,
    silent_redis_url: str,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    client = Redis.from_url(silent_redis_url if where == "hung" else "redis://127.0.0.1:1/0")
    # The app's own presence (get_support_chat_presence) on a Redis that cannot tell, with its
    # RATE_LIMIT_TIMEOUT_SECONDS budget per call.
    app.dependency_overrides.pop(get_support_chat_presence)
    app.state.redis = client
    chat = await open_chat(db_session, world.pro, team.lucia)
    try:
        with caplog.at_level(logging.WARNING):
            assert (await pro_reads(db_client, world.pro, chat)).status_code == 200
            message_id = await team_says(db_client, team.lucia, chat)
    finally:
        await client.aclose()

    assert pushes(queue) == [push_of(world.pro, chat, message_id)]
    found = [r for r in caplog.records if r.message == "chat_presence_unavailable"]
    assert [r.__dict__["step"] for r in found] == ["seen", "claim_push"]
    for record in found:
        assert (record.__dict__["chat_id"], record.__dict__["user_id"]) == (
            str(chat.id),
            str(world.pro.id),
        )
        assert "job_id" not in record.__dict__
    assert "127.0.0.1" not in caplog.text
