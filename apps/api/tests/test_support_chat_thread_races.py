"""POST /v1/support/chats/{id}/messages on real commits (#734): a send racing a close (the
team's, simulated here by the UPDATE piece 5 will run) and a send racing the pro's account
deletion end the same whichever gets the row first, never in a deadlock; and messages commit
in (created_at, id) order, so a poll never skips one."""

import asyncio
import base64
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatStatus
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
from tests.test_support_chat_api import BASE, FORBIDDEN, SUBJECT
from tests.test_support_chat_thread_api import CHAT_CLOSED

__all__ = ["world"]  # a fixture, used by name: a pro signed up for real, purged afterwards


@pytest.fixture
def settings() -> Settings:
    # A limit no test here reaches.
    return make_settings(support_chat_message_rate_limit=50)


async def open_chat(world: World) -> uuid.UUID:
    """An open chat of the world's pro, answered by its agent, committed."""
    async with world.sessions() as session:
        now = await session.scalar(select(func.now()))
        chat = SupportChat(
            pro_user_id=world.pro.id,
            subject=SUBJECT,
            status=SupportChatStatus.OPEN,
            assigned_agent_id=world.agent_id,
            accepted_at=now,
            last_message_at=now,
        )
        session.add(chat)
        await session.commit()
        return chat.id


async def close(session: AsyncSession, chat_id: uuid.UUID, agent_id: uuid.UUID) -> None:
    """The team's close as one UPDATE: the chat's row stays locked until `session` ends."""
    await session.execute(
        update(SupportChat)
        .where(SupportChat.id == chat_id)
        .values(
            status=SupportChatStatus.CLOSED,
            closed_at=func.now(),
            closed_by_id=agent_id,
            updated_at=func.now(),
        )
    )


async def send(world: World, chat_id: uuid.UUID, body: str = "Is anyone there?") -> httpx.Response:
    return await world.client.post(
        f"{BASE}/{chat_id}/messages", json={"body": body}, headers=world.pro.headers
    )


async def state(world: World, chat_id: uuid.UUID) -> tuple[SupportChat, list[SupportChatMessage]]:
    async with world.sessions() as session:
        chat = await session.get(SupportChat, chat_id)
        assert chat is not None
        statement = (
            select(SupportChatMessage)
            .where(SupportChatMessage.chat_id == chat_id)
            .order_by(SupportChatMessage.created_at, SupportChatMessage.id)
        )
        return chat, list((await session.scalars(statement)).all())


async def finish(*tasks: asyncio.Task[Any] | None) -> None:
    for task in tasks:
        if task is not None and not task.done():
            task.cancel()
    await asyncio.gather(*(t for t in tasks if t is not None), return_exceptions=True)


# --- A send and a close ----------------------------------------------------------------------


async def test_a_send_that_waited_for_a_close_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The close holds the chat's row; the send waits for it (as Postgres reports), then
    reads the chat closed and writes nothing."""
    chat_id = await open_chat(world)
    get_of_pro = SupportChatRepository.get_of_pro
    reaching = asyncio.Event()
    pids: dict[str, int] = {}

    async def finding(
        repo: SupportChatRepository, chat_id: uuid.UUID, pro_user_id: uuid.UUID, **kwargs: Any
    ) -> SupportChat | None:
        pids["send"] = await backend_pid(repo._session)
        reaching.set()
        return await get_of_pro(repo, chat_id, pro_user_id, **kwargs)

    monkeypatch.setattr(SupportChatRepository, "get_of_pro", finding)
    sending: asyncio.Task[httpx.Response] | None = None
    try:
        async with world.sessions() as closer:
            await close(closer, chat_id, world.agent_id)
            pids["close"] = await backend_pid(closer)
            sending = asyncio.create_task(send(world, chat_id))
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await reaching.wait()
            await wait_until_blocked(world.sessions, waiter=pids["send"], holder=pids["close"])
            await closer.commit()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            response = await sending
    finally:
        await finish(sending)

    assert (response.status_code, response.json()) == (409, CHAT_CLOSED)
    chat, messages = await state(world, chat_id)
    assert (chat.status, messages) == (SupportChatStatus.CLOSED, [])


async def test_a_close_that_waited_for_a_send_closes_after_its_message(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: the send holds the chat's row until its commit, so the close waits
    (as Postgres reports) and closes a chat whose last message is the send's."""
    chat_id = await open_chat(world)
    add_message = SupportChatRepository.add_message
    inserted, closing = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held(repo: SupportChatRepository, message: SupportChatMessage) -> SupportChatMessage:
        added = await add_message(repo, message)
        pids["send"] = await backend_pid(repo._session)
        inserted.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await closing.wait()
        await wait_until_blocked(world.sessions, waiter=pids["close"], holder=pids["send"])
        return added

    monkeypatch.setattr(SupportChatRepository, "add_message", held)
    sending = asyncio.create_task(send(world, chat_id))
    try:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await inserted.wait()
        async with world.sessions() as closer:
            pids["close"] = await backend_pid(closer)
            closing.set()
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await close(closer, chat_id, world.agent_id)
            await closer.commit()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            response = await sending
    finally:
        await finish(sending)

    assert response.status_code == 201, response.text
    chat, [message] = await state(world, chat_id)
    assert str(message.id) == response.json()["id"]
    assert (chat.status, chat.last_message_at) == (SupportChatStatus.CLOSED, message.created_at)
    assert chat.closed_at is not None
    assert message.created_at < chat.closed_at


# --- A send and the account deletion ---------------------------------------------------------


async def test_a_send_that_waited_for_the_account_deletion_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deletion holds the pro's row; the send, authenticated already, waits for it (as
    Postgres reports) at its first lock, then reads a deleted account and writes nothing."""
    chat_id = await open_chat(world)
    lock_for_deletion = UserService.get_for_update
    read_key_shared = UserService.get_current_key_shared
    deletion_locked, send_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        locked = await lock_for_deletion(self, user_id)
        pids["deletion"] = await backend_pid(self._session)
        deletion_locked.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await send_waiting.wait()
        await wait_until_blocked(world.sessions, waiter=pids["send"], holder=pids["deletion"])
        return locked

    async def sending(self: UserService, user_id: uuid.UUID) -> Any:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await deletion_locked.wait()
        # Read inside the transaction that will wait: it keeps its connection until its end.
        pids["send"] = await backend_pid(self._session)
        send_waiting.set()
        return await read_key_shared(self, user_id)

    monkeypatch.setattr(UserService, "get_for_update", deleting)
    monkeypatch.setattr(UserService, "get_current_key_shared", sending)

    deleted, sent = await asyncio.gather(
        delete_account(world.client, world.pro), send(world, chat_id)
    )

    assert deleted.status_code == 204, deleted.text
    assert (sent.status_code, sent.json()) == (403, FORBIDDEN)
    chat, messages = await state(world, chat_id)
    assert (chat.status, chat.subject, messages) == (SupportChatStatus.CLOSED, ERASED_TEXT, [])


async def test_an_account_deletion_that_waited_for_a_send_erases_its_message(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order. The send has locked the account and the chat and not yet written; the
    deletion waits (as Postgres reports), then erases the message the send committed. Were the
    chat locked first, the deletion would lock the account and wait for the chat in its
    erasure while the insert's foreign key waited for the account: a deadlock."""
    chat_id = await open_chat(world)
    now, lock_for_deletion = SupportChatRepository.now, UserService.get_for_update
    send_locked, deletion_started = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held_now(repo: SupportChatRepository) -> Any:
        pids["send"] = await backend_pid(repo._session)
        send_locked.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await deletion_started.wait()
        await wait_until_blocked(world.sessions, waiter=pids["deletion"], holder=pids["send"])
        return await now(repo)

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await send_locked.wait()
        # Read inside the transaction that will wait: it keeps its connection until its end.
        pids["deletion"] = await backend_pid(self._session)
        deletion_started.set()
        return await lock_for_deletion(self, user_id)

    monkeypatch.setattr(SupportChatRepository, "now", held_now)
    monkeypatch.setattr(UserService, "get_for_update", deleting)

    sent, deleted = await asyncio.gather(
        send(world, chat_id), delete_account(world.client, world.pro)
    )

    assert sent.status_code == 201, sent.text
    assert deleted.status_code == 204, deleted.text
    chat, [message] = await state(world, chat_id)
    assert (str(message.id), message.body) == (sent.json()["id"], ERASED_TEXT)
    assert (chat.status, chat.subject, chat.closed_by_id) == (
        SupportChatStatus.CLOSED,
        ERASED_TEXT,
        None,
    )


# --- The order of messages -------------------------------------------------------------------


async def test_a_send_that_began_first_and_committed_second_is_ordered_second(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The early send's transaction begins first, then waits; the late one runs and commits.
    The early one's created_at is read from the clock under the chat's lock, after that
    commit, never its transaction's start: a poll from the late message's position finds it."""
    chat_id = await open_chat(world)
    read_key_shared = UserService.get_current_key_shared
    early_in, late_done = asyncio.Event(), asyncio.Event()

    async def sharing(self: UserService, user_id: uuid.UUID) -> Any:
        account = await read_key_shared(self, user_id)
        if not early_in.is_set():
            early_in.set()
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await late_done.wait()
        return account

    monkeypatch.setattr(UserService, "get_current_key_shared", sharing)
    early: asyncio.Task[httpx.Response] | None = None
    try:
        early = asyncio.create_task(send(world, chat_id, "early"))
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await early_in.wait()
        late = await send(world, chat_id, "late")
        late_done.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            early_sent = await early
    finally:
        late_done.set()
        await finish(early)

    assert (late.status_code, early_sent.status_code) == (201, 201)
    _, messages = await state(world, chat_id)
    assert [m.body for m in messages] == ["late", "early"]
    first = messages[0]
    since = base64.urlsafe_b64encode(f"{first.created_at.isoformat()}|{first.id}".encode())
    polled = await world.client.get(
        f"{BASE}/{chat_id}/messages",
        params={"after": since.decode().rstrip("=")},
        headers=world.pro.headers,
    )
    assert polled.status_code == 200, polled.text
    assert [item["id"] for item in polled.json()["items"]] == [early_sent.json()["id"]]
