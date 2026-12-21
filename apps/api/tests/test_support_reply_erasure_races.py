"""A staff reply racing the writer's account deletion, on real commits, both orders (#818 N1).

The reply holds its ticket's row lock from before its insert to its commit; the deletion's
erasure must not read the replies before it has waited for that lock. Reply first: the deletion
waits, and the reply it then finds is deleted with the rest. Deletion first: the reply waits for
the ticket, then reads a deleted account and writes nothing."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import get_email_sender
from app.modules.audit.service import AuditService
from app.modules.support.erasure import erase_messages
from app.modules.support.models import SupportTicket, SupportTicketReply, TicketRole, TicketTopic
from app.modules.support.repository import SupportReplyRepository, SupportTicketRepository
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT, UserRole
from tests.conftest import (
    LOCK_WAIT_DEADLINE_SECONDS,
    TEST_WEB_SERVICE_SETTINGS,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.job_world import headers_for
from tests.test_account_deletion import World, delete_account, world
from tests.test_support_replies_api import FakeSender

__all__ = ["world"]  # a fixture, used by name: a customer and a pro signed up for real

MESSAGE = "My card was charged twice zq818-ticket-sentinel."
BODY = "We refunded the second charge zq818-reply-sentinel."


@pytest.fixture
def settings() -> Settings:
    # The worker's second erasure at once, as in the deletion's own tests.
    return make_settings(**TEST_WEB_SERVICE_SETTINGS, account_deletion_settle_seconds=0)


@pytest.fixture
def sender(app: FastAPI) -> Any:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


@pytest.fixture(autouse=True)
def no_staff_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """audit_log is append-only: a committed row could never be deleted, so the staff audit
    writes are recorded nowhere (the deletion's own are the world fixture's)."""

    async def recorded(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record_staff_action", recorded)


@pytest.fixture
async def ticket(world: World) -> AsyncIterator[uuid.UUID]:
    """The customer's ticket, committed; the replies on it are deleted afterwards (the world's
    purge deletes the ticket, and a reply would hold it)."""
    async with world.sessions() as session:
        row = SupportTicket(
            user_id=world.customer.id,
            role=TicketRole.CUSTOMER,
            topic=TicketTopic.PAYMENT,
            message=MESSAGE,
        )
        session.add(row)
        await session.commit()
        ticket_id = row.id
    try:
        yield ticket_id
    finally:
        async with world.sessions() as session:
            await session.execute(
                delete(SupportTicketReply).where(SupportTicketReply.ticket_id == ticket_id)
            )
            await session.commit()


async def send(world: World, ticket_id: uuid.UUID) -> httpx.Response:
    return await world.client.post(
        f"/v1/admin/support/tickets/{ticket_id}/replies",
        json={"body": BODY},
        headers=headers_for(world.agent_id, UserRole.AGENT),
    )


async def replies(world: World, ticket_id: uuid.UUID) -> list[SupportTicketReply]:
    async with world.sessions() as session:
        statement = select(SupportTicketReply).where(SupportTicketReply.ticket_id == ticket_id)
        return list((await session.scalars(statement)).all())


async def message_of(world: World, ticket_id: uuid.UUID) -> str:
    async with world.sessions() as session:
        return (
            await session.scalars(
                select(SupportTicket.message).where(SupportTicket.id == ticket_id)
            )
        ).one()


async def test_a_deletion_that_waited_for_a_reply_in_flight_deletes_it(
    world: World, ticket: uuid.UUID, sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reply has inserted and not committed, so it holds the ticket's row. The deletion
    (which holds the customer's row) erases: its ticket UPDATE waits for the reply (as Postgres
    reports); once the reply commits, the DELETE that follows finds it. Replies deleted first
    would have read the table without it, and the reply would outlive the erasure."""
    add, lock_for_deletion = SupportReplyRepository.add, UserService.get_for_update
    reply_inserted, deletion_started = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def held_add(repo: SupportReplyRepository, reply: SupportTicketReply) -> Any:
        added = await add(repo, reply)
        pids["reply"] = await backend_pid(repo._session)
        reply_inserted.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await deletion_started.wait()
        await wait_until_blocked(world.sessions, waiter=pids["deletion"], holder=pids["reply"])
        return added

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await reply_inserted.wait()
        # Read inside the transaction that will wait: it keeps its connection until its end.
        pids["deletion"] = await backend_pid(self._session)
        deletion_started.set()
        return await lock_for_deletion(self, user_id)

    monkeypatch.setattr(SupportReplyRepository, "add", held_add)
    monkeypatch.setattr(UserService, "get_for_update", deleting)

    sent, deleted = await asyncio.gather(
        send(world, ticket), delete_account(world.client, world.customer)
    )

    assert deleted.status_code == 204, deleted.text
    # The staff member's own answer is either the reply (201) or, when the deletion was quicker
    # than its last read, a 404: nothing here depends on which.
    assert sent.status_code in (201, 404), sent.text
    assert await replies(world, ticket) == []
    assert await message_of(world, ticket) == ERASED_TEXT


async def test_a_reply_that_waited_for_the_deletion_is_refused_and_writes_nothing(
    world: World, ticket: uuid.UUID, sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: the deletion has erased the ticket and not committed, so it holds the
    ticket's row. The reply waits for it (as Postgres reports), then reads a deleted account:
    409, no reply, no email."""
    real_lock: Callable[..., Coroutine[Any, Any, Any]] = SupportTicketRepository.get_for_update
    erased, reply_waiting = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}

    async def erasing(session: AsyncSession, user_id: uuid.UUID) -> int:
        count = await erase_messages(session, user_id)
        pids["deletion"] = await backend_pid(session)
        erased.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await reply_waiting.wait()
        await wait_until_blocked(world.sessions, waiter=pids["reply"], holder=pids["deletion"])
        return count

    async def locking(self: SupportTicketRepository, ticket_id: uuid.UUID) -> Any:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await erased.wait()
        pids["reply"] = await backend_pid(self._session)
        reply_waiting.set()
        return await real_lock(self, ticket_id)

    monkeypatch.setattr("app.modules.accounts.eraser.erase_messages", erasing)
    monkeypatch.setattr(SupportTicketRepository, "get_for_update", locking)

    deleted, sent = await asyncio.gather(
        delete_account(world.client, world.customer), send(world, ticket)
    )

    assert deleted.status_code == 204, deleted.text
    assert (sent.status_code, sent.json()["error"]["code"]) == (409, "no_recipient")
    assert sender.sent == []
    assert await replies(world, ticket) == []
    assert await message_of(world, ticket) == ERASED_TEXT
