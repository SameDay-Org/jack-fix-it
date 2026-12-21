"""POST /v1/support/chats on real commits (#733): two creates of one pro at once write one
chat, and a create racing the pro's account deletion leaves no chat waiting for a deleted
pro, whichever gets the account's row first."""

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings
from app.modules.support_chat.models import SupportChat, SupportChatStatus
from app.modules.support_chat.repository import SupportChatRepository
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT
from tests.conftest import (
    LOCK_WAIT_DEADLINE_SECONDS,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.test_account_deletion import World, delete_account, world
from tests.test_support_chat_api import ACTIVE, BASE, FORBIDDEN, SUBJECT

__all__ = ["world"]  # a fixture, used by name: a pro signed up for real, purged afterwards


@pytest.fixture
def settings() -> Settings:
    # A limit no test here reaches: five creates at once are five attempts.
    return make_settings(support_chat_create_limit=50)


async def start(world: World) -> httpx.Response:
    return await world.client.post(BASE, json={"subject": SUBJECT}, headers=world.pro.headers)


async def chats(world: World) -> list[SupportChat]:
    async with world.sessions() as session:
        statement = select(SupportChat).where(SupportChat.pro_user_id == world.pro.id)
        return list((await session.scalars(statement)).all())


async def test_simultaneous_creates_write_one_chat(world: World) -> None:
    async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
        responses = await asyncio.gather(*(start(world) for _ in range(5)))

    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409, 409]
    [created] = [r for r in responses if r.status_code == 201]
    assert all(r.json() == ACTIVE for r in responses if r.status_code == 409)
    [chat] = await chats(world)
    assert (str(chat.id), chat.status) == (created.json()["id"], SupportChatStatus.REQUESTED)


@pytest.mark.parametrize("first_ends", ["committed", "rolled_back"])
async def test_a_create_waits_for_the_one_in_flight_and_the_index_decides(
    world: World, monkeypatch: pytest.MonkeyPatch, first_ends: str
) -> None:
    """The first create has inserted its chat and not committed. The second inserts too: the
    unique index makes it wait, as Postgres reports. Once the first commits, the second is the
    409; had the first failed instead, the second's chat is the pro's one active chat."""
    pids: list[int] = []
    both_inserting, first_inserted, go = asyncio.Event(), asyncio.Event(), asyncio.Event()
    add = SupportChatRepository.add

    async def held_add(repo: SupportChatRepository, chat: SupportChat) -> SupportChat:
        pids.append(await backend_pid(repo._session))
        if len(pids) == 2:
            both_inserting.set()
        added = await add(repo, chat)
        if not first_inserted.is_set():
            first_inserted.set()
            await go.wait()
            if first_ends == "rolled_back":
                raise RuntimeError("probe failure")
        return added

    monkeypatch.setattr(SupportChatRepository, "add", held_add)
    first = asyncio.create_task(start(world))
    second: asyncio.Task[httpx.Response] | None = None
    try:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await first_inserted.wait()
            second = asyncio.create_task(start(world))
            await both_inserting.wait()
        await wait_until_blocked(world.sessions, waiter=pids[1], holder=pids[0])
        go.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            one, other = await first, await second
    finally:
        go.set()
        for task in (first, second):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in (first, second) if t is not None), return_exceptions=True)

    [chat] = await chats(world)
    if first_ends == "committed":
        assert (one.status_code, other.status_code, other.json()) == (201, 409, ACTIVE)
        assert str(chat.id) == one.json()["id"]
    else:
        assert (one.status_code, other.status_code) == (500, 201)
        assert str(chat.id) == other.json()["id"]


async def test_a_create_that_waited_for_the_account_deletion_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deletion holds the pro's row; the create, authenticated already, waits for it (as
    Postgres reports), then reads a deleted account and writes nothing. Without that read the
    insert would wait on its foreign key and then leave a chat waiting for a deleted pro."""
    lock_for_deletion, read_shared = UserService.get_for_update, UserService.get_current_shared
    deletion_locked, create_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        locked = await lock_for_deletion(self, user_id)
        pids["deletion"] = await backend_pid(self._session)
        deletion_locked.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await create_waiting.wait()
        await wait_until_blocked(world.sessions, waiter=pids["create"], holder=pids["deletion"])
        return locked

    async def creating(self: UserService, user_id: uuid.UUID) -> Any:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await deletion_locked.wait()
        # Read inside the transaction that will wait: it keeps its connection until its end.
        pids["create"] = await backend_pid(self._session)
        create_waiting.set()
        return await read_shared(self, user_id)

    monkeypatch.setattr(UserService, "get_for_update", deleting)
    monkeypatch.setattr(UserService, "get_current_shared", creating)

    deleted, started = await asyncio.gather(delete_account(world.client, world.pro), start(world))

    assert deleted.status_code == 204, deleted.text
    assert (started.status_code, started.json()) == (403, FORBIDDEN)
    assert await chats(world) == []


async def test_an_account_deletion_that_waited_for_a_create_erases_and_closes_its_chat(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: the create holds the pro's row until its commit, so the deletion waits
    (as Postgres reports) and its erasure then finds the chat."""
    add, lock_for_deletion = SupportChatRepository.add, UserService.get_for_update
    create_inserted, deletion_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held_add(repo: SupportChatRepository, chat: SupportChat) -> SupportChat:
        added = await add(repo, chat)
        pids["create"] = await backend_pid(repo._session)
        create_inserted.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await deletion_waiting.wait()
        await wait_until_blocked(world.sessions, waiter=pids["deletion"], holder=pids["create"])
        return added

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await create_inserted.wait()
        # Read inside the transaction that will wait: it keeps its connection until its end.
        pids["deletion"] = await backend_pid(self._session)
        deletion_waiting.set()
        return await lock_for_deletion(self, user_id)

    monkeypatch.setattr(SupportChatRepository, "add", held_add)
    monkeypatch.setattr(UserService, "get_for_update", deleting)

    started, deleted = await asyncio.gather(start(world), delete_account(world.client, world.pro))

    assert started.status_code == 201, started.text
    assert deleted.status_code == 204, deleted.text
    [chat] = await chats(world)
    assert (str(chat.id), chat.subject) == (started.json()["id"], ERASED_TEXT)
    assert (chat.status, chat.closed_by_id) == (SupportChatStatus.CLOSED, None)
    assert chat.closed_at is not None
    [(_, _, _, _, after)] = world.audits
    assert (after["support_chats"], after["support_chats_closed"]) == (1, 1)
