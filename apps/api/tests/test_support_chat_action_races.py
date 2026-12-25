"""The team's support chat actions on real commits (#736): two accepts at once open the chat once;
an accept and the pro's account deletion end the same whichever locks first, never in a
deadlock; the team's and the pro's messages commit in (created_at, id) order; a close and the
pro's send run one after the other; a deactivation and its agent's send too; a hand-over and
the turning off of the new assignee's support_chat too; and an audit write that fails leaves
nothing of the action. The lock order is support_chat.actions'."""

import asyncio
import uuid
from collections.abc import Awaitable, Coroutine
from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.modules.audit.service import AuditService
from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatStatus
from app.modules.support_chat.repository import SupportChatRepository
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT, UserRole, UserStatus
from tests.conftest import (
    LOCK_WAIT_DEADLINE_SECONDS,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.job_world import Party, headers_for
from tests.staff_helpers import grant
from tests.test_account_deletion import World, delete_account, world
from tests.test_devices_api import wait_until_blocking
from tests.test_staff_deactivation_api import deactivate
from tests.test_staff_permissions_api import put as set_permission
from tests.test_support_chat_actions_api import ALREADY_ACCEPTED, LACKS_PERMISSION, ROUTES, act
from tests.test_support_chat_api import FORBIDDEN, SUBJECT
from tests.test_support_chat_thread_api import CHAT_CLOSED
from tests.test_support_chat_thread_races import finish, open_chat, state
from tests.test_support_chat_thread_races import send as pro_send

__all__ = ["world"]  # a fixture, used by name: a pro signed up for real, purged afterwards

OPEN, CLOSED = SupportChatStatus.OPEN, SupportChatStatus.CLOSED
Audited = list[tuple[uuid.UUID, str, uuid.UUID]]


@pytest.fixture
def settings() -> Settings:
    # Limits no test here reaches.
    return make_settings(
        support_chat_message_rate_limit=50, support_chat_staff_message_rate_limit=50
    )


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> Audited:
    """The audit writes, recorded, not written: audit_log is append-only, so a committed row
    could never be deleted (the world's purge deletes its users)."""
    rows: Audited = []

    async def staff_action(
        self: AuditService,
        actor_id: uuid.UUID,
        action: Any,
        entity: Any,
        *args: object,
        **kwargs: object,
    ) -> None:
        rows.append((actor_id, str(action), entity.id))

    async def admin_action(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record_staff_action", staff_action)
    monkeypatch.setattr(AuditService, "record", admin_action)
    return rows


def agent_of(world: World) -> Party:
    """The world's agent, with a token."""
    return Party(world.agent_id, headers_for(world.agent_id, UserRole.AGENT))


async def staff(world: World, role: UserRole = UserRole.AGENT) -> Party:
    """Another committed staff member, purged with the world."""
    async with world.sessions() as session:
        user = User(
            email=f"staff-{uuid.uuid4().hex[:12]}@example.com", password_hash="x", role=role
        )
        session.add(user)
        await session.flush()
        if role is UserRole.AGENT:
            await grant(session, user.id)
        await session.commit()
        user_id = user.id
    world.users.append(user_id)
    return Party(user_id, headers_for(user_id, role))


async def requested_chat(world: World) -> uuid.UUID:
    """A requested chat of the world's pro, committed."""
    async with world.sessions() as session:
        chat = SupportChat(
            pro_user_id=world.pro.id, subject=SUBJECT, status=SupportChatStatus.REQUESTED
        )
        session.add(chat)
        await session.commit()
        return chat.id


def columns(chat: SupportChat) -> tuple[object, ...]:
    return (
        chat.status,
        chat.assigned_agent_id,
        chat.accepted_at,
        chat.last_message_at,
        chat.closed_at,
        chat.closed_by_id,
    )


async def within(awaitable: Awaitable[Any]) -> Any:
    async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
        return await awaitable


# --- Two accepts ----------------------------------------------------------------------------


async def test_the_slower_of_two_accepts_waits_for_the_first_then_gets_a_409(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first accept holds the chat's row until its commit; the second waits for it (as
    Postgres reports), then reads the chat open and writes nothing. The chat each request read
    before its lock is held (as any caller of the session may hold it): the locked read must
    read the row as last committed, not the copy the session keeps."""
    chat_id = await requested_chat(world)
    first, second = agent_of(world), await staff(world)
    get, add_message = SupportChatRepository.get, SupportChatRepository.add_message
    first_inside, second_locking = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}
    held_reads: list[SupportChat | None] = []
    # Per locked read: whether it answered the very object the request held, and its status.
    locked_reads: list[tuple[bool, SupportChatStatus | None]] = []

    async def locking(
        repo: SupportChatRepository, chat_id: uuid.UUID, *, lock: bool = False
    ) -> SupportChat | None:
        if lock and first_inside.is_set():
            pids["second"] = await backend_pid(repo._session)
            second_locking.set()
        found = await get(repo, chat_id, lock=lock)
        if not lock:
            held_reads.append(found)
        else:
            locked_reads.append((found is held_reads[-1], found.status if found else None))
        return found

    async def held(repo: SupportChatRepository, message: SupportChatMessage) -> SupportChatMessage:
        added = await add_message(repo, message)
        if not first_inside.is_set():
            pids["first"] = await backend_pid(repo._session)
            first_inside.set()
            await within(second_locking.wait())
            await wait_until_blocked(world.sessions, waiter=pids["second"], holder=pids["first"])
        return added

    monkeypatch.setattr(SupportChatRepository, "get", locking)
    monkeypatch.setattr(SupportChatRepository, "add_message", held)
    accepting = asyncio.create_task(act(world.client, "accept", first.headers, chat_id, body="1"))
    late: asyncio.Task[httpx.Response] | None = None
    try:
        await within(first_inside.wait())
        late = asyncio.create_task(act(world.client, "accept", second.headers, chat_id, body="2"))
        won, lost = await within(asyncio.gather(accepting, late))
    finally:
        await finish(accepting, late)

    assert won.status_code == 200, won.text
    assert (lost.status_code, lost.json()) == (409, ALREADY_ACCEPTED)
    chat, [message] = await state(world, chat_id)
    assert (chat.status, chat.assigned_agent_id, message.sender_id, message.body) == (
        OPEN,
        first.id,
        first.id,
        "1",
    )
    assert chat.accepted_at == chat.last_message_at == message.created_at
    assert audited == [(first.id, "support_chat.accept", chat_id)]
    # The same objects each request held: refreshed under the lock, the second reads it open.
    assert locked_reads == [(True, SupportChatStatus.REQUESTED), (True, OPEN)]


async def test_accepts_at_once_open_the_chat_once(world: World, audited: Audited) -> None:
    chat_id = await requested_chat(world)
    agents = [agent_of(world), await staff(world), await staff(world, UserRole.ADMIN)]

    responses = await within(
        asyncio.gather(
            *(
                act(world.client, "accept", a.headers, chat_id, body=str(i))
                for i, a in enumerate(agents)
            )
        )
    )

    assert sorted(r.status_code for r in responses) == [200, 409, 409]
    assert all(r.json() == ALREADY_ACCEPTED for r in responses if r.status_code == 409)
    [winner] = [i for i, r in enumerate(responses) if r.status_code == 200]
    chat, [message] = await state(world, chat_id)
    assert (chat.status, chat.assigned_agent_id, message.body) == (
        OPEN,
        agents[winner].id,
        str(winner),
    )
    assert [row[1] for row in audited] == ["support_chat.accept"]


# --- An accept and the account deletion -----------------------------------------------------


async def test_an_accept_that_waited_for_the_account_deletion_is_refused(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deletion holds the pro's row; the accept waits for it (as Postgres reports) at the
    pro's FOR KEY SHARE, before the chat's lock, then reads the chat the erasure closed."""
    chat_id = await requested_chat(world)
    lock_for_deletion = UserService.get_for_update
    read_key_shared = UserService.get_current_key_shared
    deletion_locked, accept_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        locked = await lock_for_deletion(self, user_id)
        pids["deletion"] = await backend_pid(self._session)
        deletion_locked.set()
        await within(accept_waiting.wait())
        await wait_until_blocked(world.sessions, waiter=pids["accept"], holder=pids["deletion"])
        return locked

    async def accepting(self: UserService, user_id: uuid.UUID) -> Any:
        await within(deletion_locked.wait())
        # Read inside the transaction that will wait: it keeps its connection until its end.
        pids["accept"] = await backend_pid(self._session)
        accept_waiting.set()
        return await read_key_shared(self, user_id)

    monkeypatch.setattr(UserService, "get_for_update", deleting)
    monkeypatch.setattr(UserService, "get_current_key_shared", accepting)

    deleted, accepted = await within(
        asyncio.gather(
            delete_account(world.client, world.pro),
            act(world.client, "accept", agent_of(world).headers, chat_id),
        )
    )

    assert deleted.status_code == 204, deleted.text
    assert (accepted.status_code, accepted.json()) == (409, CHAT_CLOSED)
    chat, messages = await state(world, chat_id)
    assert (chat.status, chat.subject, chat.assigned_agent_id, messages) == (
        CLOSED,
        ERASED_TEXT,
        None,
        [],
    )
    assert audited == []


async def test_an_account_deletion_that_waited_for_an_accept_erases_its_message(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: the accept has locked the pro's row and the chat's; the deletion waits
    (as Postgres reports), then erases the team's first message with the rest."""
    chat_id = await requested_chat(world)
    now, lock_for_deletion = SupportChatRepository.now, UserService.get_for_update
    accept_locked, deletion_started = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held_now(repo: SupportChatRepository) -> Any:
        pids["accept"] = await backend_pid(repo._session)
        accept_locked.set()
        await within(deletion_started.wait())
        await wait_until_blocked(world.sessions, waiter=pids["deletion"], holder=pids["accept"])
        return await now(repo)

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        await within(accept_locked.wait())
        pids["deletion"] = await backend_pid(self._session)
        deletion_started.set()
        return await lock_for_deletion(self, user_id)

    monkeypatch.setattr(SupportChatRepository, "now", held_now)
    monkeypatch.setattr(UserService, "get_for_update", deleting)

    accepted, deleted = await within(
        asyncio.gather(
            act(world.client, "accept", agent_of(world).headers, chat_id),
            delete_account(world.client, world.pro),
        )
    )

    assert accepted.status_code == 200, accepted.text
    assert deleted.status_code == 204, deleted.text
    chat, [message] = await state(world, chat_id)
    assert (str(message.id), message.body, message.from_staff) == (
        accepted.json()["message"]["id"],
        ERASED_TEXT,
        True,
    )
    assert (chat.status, chat.subject, chat.assigned_agent_id, chat.closed_by_id) == (
        CLOSED,
        ERASED_TEXT,
        world.agent_id,
        None,
    )


# --- The order of messages ------------------------------------------------------------------


@pytest.mark.parametrize("early_side", ["staff", "pro"])
async def test_a_message_that_began_first_and_committed_second_is_ordered_second(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch, early_side: str
) -> None:
    """The early send has locked the pro's row and waits before the chat's lock; the other
    side's send runs and commits. The early one's created_at is read from the clock under the
    chat's lock, after that commit: the team's and the pro's messages commit in (created_at,
    id) order, so a poll never skips one."""
    chat_id = await open_chat(world)
    agent = agent_of(world)
    read_key_shared = UserService.get_current_key_shared
    early_in, late_done = asyncio.Event(), asyncio.Event()

    async def sharing(self: UserService, user_id: uuid.UUID) -> Any:
        account = await read_key_shared(self, user_id)
        if not early_in.is_set():
            early_in.set()
            await within(late_done.wait())
        return account

    def send_as(side: str, body: str) -> Coroutine[Any, Any, httpx.Response]:
        if side == "pro":
            return pro_send(world, chat_id, body)
        return act(world.client, "send", agent.headers, chat_id, body=body)

    monkeypatch.setattr(UserService, "get_current_key_shared", sharing)
    early: asyncio.Task[httpx.Response] | None = None
    try:
        early = asyncio.create_task(send_as(early_side, "early"))
        await within(early_in.wait())
        late = await within(send_as("pro" if early_side == "staff" else "staff", "late"))
        late_done.set()
        early_sent = await within(early)
    finally:
        await finish(early)

    assert (late.status_code, early_sent.status_code) == (201, 201), (late.text, early_sent.text)
    chat, messages = await state(world, chat_id)
    assert [(m.body, m.from_staff) for m in messages] == [
        ("late", early_side == "pro"),
        ("early", early_side == "staff"),
    ]
    assert messages[0].created_at < messages[1].created_at == chat.last_message_at


# --- A close and the pro's send -------------------------------------------------------------


async def test_a_pro_send_that_waited_for_the_close_is_refused(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The close holds the chat's row; the pro's send waits for it (as Postgres reports), then
    reads the chat closed and writes nothing."""
    chat_id = await open_chat(world)
    now, get_of_pro = SupportChatRepository.now, SupportChatRepository.get_of_pro
    close_locked, send_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held_now(repo: SupportChatRepository) -> datetime:
        if not close_locked.is_set():
            pids["close"] = await backend_pid(repo._session)
            close_locked.set()
            await within(send_waiting.wait())
            await wait_until_blocked(world.sessions, waiter=pids["send"], holder=pids["close"])
        return await now(repo)

    async def finding(
        repo: SupportChatRepository, chat_id: uuid.UUID, pro_user_id: uuid.UUID, **kwargs: Any
    ) -> SupportChat | None:
        if kwargs.get("lock"):
            pids["send"] = await backend_pid(repo._session)
            send_waiting.set()
        return await get_of_pro(repo, chat_id, pro_user_id, **kwargs)

    monkeypatch.setattr(SupportChatRepository, "now", held_now)
    monkeypatch.setattr(SupportChatRepository, "get_of_pro", finding)
    closing = asyncio.create_task(act(world.client, "close", agent_of(world).headers, chat_id))
    try:
        await within(close_locked.wait())
        sent, closed = await within(asyncio.gather(pro_send(world, chat_id), closing))
    finally:
        await finish(closing)

    assert closed.status_code == 200, closed.text
    assert (sent.status_code, sent.json()) == (409, CHAT_CLOSED)
    chat, messages = await state(world, chat_id)
    assert (chat.status, chat.closed_by_id, messages) == (CLOSED, world.agent_id, [])
    assert audited == [(world.agent_id, "support_chat.close", chat_id)]


async def test_a_close_that_waited_for_a_pro_send_closes_after_its_message(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: the send holds the chat's row until its commit; the close waits (as
    Postgres reports), then reads the clock under the lock: closed after the message."""
    chat_id = await open_chat(world)
    add_message, get = SupportChatRepository.add_message, SupportChatRepository.get
    inserted, closing = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held(repo: SupportChatRepository, message: SupportChatMessage) -> SupportChatMessage:
        added = await add_message(repo, message)
        pids["send"] = await backend_pid(repo._session)
        inserted.set()
        await within(closing.wait())
        await wait_until_blocked(world.sessions, waiter=pids["close"], holder=pids["send"])
        return added

    async def locking(
        repo: SupportChatRepository, chat_id: uuid.UUID, *, lock: bool = False
    ) -> SupportChat | None:
        if lock:
            pids["close"] = await backend_pid(repo._session)
            closing.set()
        return await get(repo, chat_id, lock=lock)

    monkeypatch.setattr(SupportChatRepository, "add_message", held)
    monkeypatch.setattr(SupportChatRepository, "get", locking)
    sending = asyncio.create_task(pro_send(world, chat_id))
    try:
        await within(inserted.wait())
        closed, sent = await within(
            asyncio.gather(act(world.client, "close", agent_of(world).headers, chat_id), sending)
        )
    finally:
        await finish(sending)

    assert sent.status_code == 201, sent.text
    assert closed.status_code == 200, closed.text
    chat, [message] = await state(world, chat_id)
    assert (chat.status, chat.last_message_at) == (CLOSED, message.created_at)
    assert chat.closed_at is not None
    assert message.created_at < chat.closed_at


async def test_a_close_that_began_first_and_committed_second_closes_after_the_message(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The close's transaction begins and waits before the chat's lock; the pro's send runs and
    commits. closed_at is read from the clock under the chat's lock, after that commit, never
    the close's transaction start: a chat is never closed before its last message."""
    chat_id = await open_chat(world)
    get = SupportChatRepository.get
    close_in, send_done = asyncio.Event(), asyncio.Event()

    async def locking(
        repo: SupportChatRepository, chat_id: uuid.UUID, *, lock: bool = False
    ) -> SupportChat | None:
        if lock and not close_in.is_set():
            close_in.set()
            await within(send_done.wait())
        return await get(repo, chat_id, lock=lock)

    monkeypatch.setattr(SupportChatRepository, "get", locking)
    closing: asyncio.Task[httpx.Response] | None = None
    try:
        closing = asyncio.create_task(act(world.client, "close", agent_of(world).headers, chat_id))
        await within(close_in.wait())
        sent = await within(pro_send(world, chat_id))
        send_done.set()
        closed = await within(closing)
    finally:
        await finish(closing)

    assert sent.status_code == 201, sent.text
    assert closed.status_code == 200, closed.text
    chat, [message] = await state(world, chat_id)
    assert chat.closed_at is not None
    assert chat.closed_at > message.created_at == chat.last_message_at


# --- A deactivation and its agent's send ----------------------------------------------------


async def test_a_staff_send_that_waited_for_the_agents_deactivation_is_refused(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deactivation (#722) holds the agent's row and takes no chat lock; the agent's send,
    authenticated already, waits for it (as Postgres reports) at its first lock, then reads a
    suspended account and writes nothing. The chat stays theirs (only an admin hands it over),
    and reaches the admins' badges."""
    chat_id = await open_chat(world)
    agent, admin = agent_of(world), await staff(world, UserRole.ADMIN)
    lock_for_status, read_shared = UserService.get_for_status_change, UserService.get_current_shared
    deactivation_locked, send_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def changing(self: UserService, user_id: uuid.UUID) -> Any:
        locked = await lock_for_status(self, user_id)
        pids["deactivation"] = await backend_pid(self._session)
        deactivation_locked.set()
        await within(send_waiting.wait())
        await wait_until_blocked(world.sessions, waiter=pids["send"], holder=pids["deactivation"])
        return locked

    async def sharing(self: UserService, user_id: uuid.UUID) -> Any:
        if user_id == agent.id:
            await within(deactivation_locked.wait())
            pids["send"] = await backend_pid(self._session)
            send_waiting.set()
        return await read_shared(self, user_id)

    monkeypatch.setattr(UserService, "get_for_status_change", changing)
    monkeypatch.setattr(UserService, "get_current_shared", sharing)

    deactivated, sent = await within(
        asyncio.gather(
            deactivate(world.client, admin.headers, agent.id),
            act(world.client, "send", agent.headers, chat_id),
        )
    )

    assert deactivated.status_code == 200, deactivated.text
    assert (sent.status_code, sent.json()) == (403, FORBIDDEN)
    chat, messages = await state(world, chat_id)
    assert (chat.status, chat.assigned_agent_id, messages) == (OPEN, agent.id, [])
    async with world.sessions() as session:
        status = await session.scalar(select(User.status).where(User.id == agent.id))
    assert status is UserStatus.SUSPENDED
    assert audited == []


# --- A hand-over and the new assignee's support_chat turned off (#909) ----------------------


async def test_a_hand_over_that_waited_for_the_permission_turned_off_is_refused(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change holds the new assignee's row; the hand-over waits for it (as Postgres
    reports), then reads them without support_chat: 422 and the chat stays where it was."""
    chat_id = await open_chat(world)
    admin, target = await staff(world, UserRole.ADMIN), await staff(world)
    lock_for_change = UserService.get_for_status_change
    locked = asyncio.Event()

    async def changing(self: UserService, user_id: uuid.UUID) -> Any:
        account = await lock_for_change(self, user_id)
        holder = await backend_pid(self._session)
        locked.set()
        await wait_until_blocking(world.sessions, holder=holder)
        return account

    monkeypatch.setattr(UserService, "get_for_status_change", changing)
    turning_off = asyncio.create_task(
        set_permission(world.client, admin.headers, target.id, "support_chat", False)
    )
    try:
        await within(locked.wait())
        handed, turned_off = await within(
            asyncio.gather(
                act(world.client, "reassign", admin.headers, chat_id, agent_id=target.id),
                turning_off,
            )
        )
    finally:
        await finish(turning_off)

    assert turned_off.status_code == 200, turned_off.text
    assert (handed.status_code, handed.json()) == (422, LACKS_PERMISSION)
    chat, _ = await state(world, chat_id)
    assert (chat.status, chat.assigned_agent_id) == (OPEN, world.agent_id)
    assert audited == []


async def test_a_permission_turned_off_waits_for_the_hand_over_that_read_it(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: the hand-over holds the new assignee's row and goes on; the change
    waits (as Postgres reports) for its commit. The chat is theirs, and from then on the
    admins' badge has it."""
    chat_id = await open_chat(world)
    admin, target = await staff(world, UserRole.ADMIN), await staff(world)
    get = SupportChatRepository.get
    locked = asyncio.Event()

    async def locking(
        repo: SupportChatRepository, chat_id: uuid.UUID, *, lock: bool = False
    ) -> SupportChat | None:
        if lock:  # after the new assignee's row and permissions
            holder = await backend_pid(repo._session)
            locked.set()
            await wait_until_blocking(world.sessions, holder=holder)
        return await get(repo, chat_id, lock=lock)

    monkeypatch.setattr(SupportChatRepository, "get", locking)
    handing = asyncio.create_task(
        act(world.client, "reassign", admin.headers, chat_id, agent_id=target.id)
    )
    try:
        await within(locked.wait())
        turned_off, handed = await within(
            asyncio.gather(
                set_permission(world.client, admin.headers, target.id, "support_chat", False),
                handing,
            )
        )
    finally:
        await finish(handing)

    assert (handed.status_code, turned_off.status_code) == (200, 200), (
        handed.text,
        turned_off.text,
    )
    chat, _ = await state(world, chat_id)
    assert (chat.status, chat.assigned_agent_id) == (OPEN, target.id)
    assert audited == [(admin.id, "support_chat.reassign", chat_id)]
    assert "support_chat" not in turned_off.json()["permissions"]


# --- An audit write that fails --------------------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
async def test_an_audit_failure_leaves_nothing_of_the_action(
    world: World, audited: Audited, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Any failure of the audit write (here an error the service does not expect) is a 500,
    and the action's transaction commits nothing."""

    async def fail(self: AuditService, *args: object, **kwargs: object) -> None:
        raise RuntimeError("probe failure")

    monkeypatch.setattr(AuditService, "record_staff_action", fail)
    chat_id = await (requested_chat(world) if route == "accept" else open_chat(world))
    caller = await staff(world, UserRole.ADMIN) if route == "reassign" else agent_of(world)
    target = await staff(world)
    chat, messages = await state(world, chat_id)
    before = (columns(chat), [m.id for m in messages])

    response = await act(world.client, route, caller.headers, chat_id, agent_id=target.id)

    assert response.status_code == 500
    chat, messages = await state(world, chat_id)
    assert (columns(chat), [m.id for m in messages]) == before
    async with world.sessions() as session:
        written = await session.scalar(
            select(func.count())
            .select_from(SupportChatMessage)
            .where(SupportChatMessage.chat_id == chat_id)
        )
    assert written == 0
