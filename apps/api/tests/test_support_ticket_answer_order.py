"""A ticket's answers have the times of the order they were committed in (#783). The writer's read
position is the time of an answer, so one that commits later must have a later time, however early
its request began: with the transaction's start, it would sort before an answer they have read
already and never show as unread.

Real commits and separate connections; nothing sleeps, a request is paused on an event. The mail's
side of the same rule is in tests/test_support_inbound_races.py."""

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select

from app.modules.support.models import SupportTicket
from app.modules.support.repository import SupportTicketRepository
from tests.conftest import Committed, backend_pid
from tests.job_world import Party
from tests.test_account_deletion import World, world
from tests.test_devices_api import wait_until_blocking
from tests.test_support_replies_api import FakeSender, sender
from tests.test_support_reply_lock_order import (
    WAIT,
    Erasable,
    answers_of,
    erasable,
    send_by,
    settings,
)
from tests.test_support_ticket_answers_api import mark, marked, shown

__all__ = ["erasable", "sender", "settings", "world"]  # fixtures, used by name


async def test_an_answer_that_began_first_and_committed_last_is_the_newest_and_unread(
    committed: Committed,
    world: World,
    erasable: Erasable,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = Party(world.customer.id, world.customer.headers)
    ticket_id = erasable.send_ticket.id
    lock = SupportTicketRepository.get_for_update
    began, release = asyncio.Event(), asyncio.Event()

    async def lock_later(
        self: SupportTicketRepository, locked_id: uuid.UUID
    ) -> SupportTicket | None:
        if not began.is_set():
            # The first request's transaction has its now() from here on; its lock comes later.
            await self._session.execute(select(func.now()))
            began.set()
            await release.wait()
        return await lock(self, locked_id)

    monkeypatch.setattr(SupportTicketRepository, "get_for_update", lock_later)
    slow = asyncio.create_task(send_by(committed, erasable.first, ticket_id))
    try:
        await asyncio.wait_for(began.wait(), WAIT)
        [quick] = await answers_of(
            asyncio.create_task(send_by(committed, erasable.second, ticket_id))
        )
        quick_id = quick.json()["id"]
        on_screen = await shown(committed.client, writer, ticket_id)
        assert [answer["id"] for answer in on_screen["replies"]] == [quick_id]
        assert await marked(committed.client, writer, ticket_id, quick_id) is False
    finally:
        release.set()
    [late] = await answers_of(slow)
    late_id = late.json()["id"]

    found = await shown(committed.client, writer, ticket_id)

    assert [answer["id"] for answer in found["replies"]] == [quick_id, late_id]
    assert (found["reply_count"], found["has_unread_reply"]) == (2, True)
    assert await marked(committed.client, writer, ticket_id, late_id) is False


async def test_a_late_mark_of_an_older_answer_never_moves_the_position_back(
    committed: Committed,
    world: World,
    erasable: Erasable,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two phones of one person. The newest answer's mark is written and not committed when the
    older one's asks for the row, as Postgres reports: it began before the newest was read, and
    what it then finds decides."""
    writer = Party(world.customer.id, world.customer.headers)
    ticket_id = erasable.send_ticket.id
    answer_ids: list[Any] = []
    for _ in range(2):
        [answer] = await answers_of(
            asyncio.create_task(send_by(committed, erasable.first, ticket_id))
        )
        answer_ids.append(answer.json()["id"])
    older, newest = answer_ids
    move = SupportTicketRepository.move_read
    written = asyncio.Event()

    async def move_then_wait(self: SupportTicketRepository, *args: Any) -> None:
        await move(self, *args)
        if not written.is_set():
            holder = await backend_pid(self._session)
            written.set()
            await wait_until_blocking(committed.sessions, holder=holder)

    monkeypatch.setattr(SupportTicketRepository, "move_read", move_then_wait)
    first = asyncio.create_task(mark(committed.client, writer, ticket_id, newest))
    try:
        await asyncio.wait_for(written.wait(), WAIT)
        late = await asyncio.wait_for(mark(committed.client, writer, ticket_id, older), WAIT * 3)
        done = await asyncio.wait_for(first, WAIT)
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)

    for response in (done, late):
        assert (response.status_code, response.json()) == (200, {"has_unread_reply": False})
    found = await shown(committed.client, writer, ticket_id)
    assert (found["reply_count"], found["has_unread_reply"]) == (2, False)
