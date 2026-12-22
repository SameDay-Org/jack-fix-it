"""The lock order of a support reply's writers, with real commits (#833).

Every writer of a reply takes its locks in ONE order: the row (the ticket's for a send, the
reply's for a resend), then the staff member's budget, then the day's cap for all staff. A send and
a resend of the SAME staff member that took the last two in opposite orders would each hold one and
wait for the other: a deadlock, which Postgres ends by killing one request after a second (a 500).
The Vault's probe on PR #832 (N5): with the order reversed in the resend, 23 of 32 concurrent
requests died so, and no test noticed.

The tests below are deterministic, not a race to be lucky in: the first request is held right after
it counted its staff member's emails (so it holds the staff lock, and, in the order as written, not
the cap's yet), the second is started and waits until it is queued on a lock, and only then is the
first let go. With one order for both nothing waits in a circle; with either reversed, the held one
needs a lock the other already has. `tests/test_support_reply_followups.py` and
`test_support_replies_api.py` hold the same way to prove the limits are exact; the circle needs both
kinds of writer at once, which only these do."""

import asyncio
import uuid
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from app.modules.support.models import SupportTicket
from app.modules.support.repository import SupportReplyRepository
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, Committed, make_settings
from tests.job_world import Party
from tests.test_support_replies_api import (
    REPLY,
    FakeSender,
    committed_ticket,
    committed_world,
    failed_reply,
    reply_path,
    sender,
)

__all__ = ["committed_world", "sender"]  # fixtures, used by name

WAIT: Final = 10  # seconds: far above what a request that is not deadlocked takes


@pytest.fixture
def settings() -> Settings:
    # The limits are far away: nothing in these tests is refused, so every answer must succeed.
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_max_per_ticket=50,
        support_reply_daily_limit_per_staff=50,
        support_reply_daily_cap=100,
    )


async def advisory_locks_waiting(committed: Committed) -> int:
    async with committed.sessions() as session:
        return int(
            await session.scalar(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            )
            or 0
        )


@pytest.mark.parametrize("held", ["send", "resend"])
async def test_a_send_and_a_resend_of_one_staff_member_never_wait_on_each_other_in_a_circle(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    held: str,
) -> None:
    """`held` is the request that is paused holding the staff lock while the other one queues:
    a send held (the resend must wait for its lock) or a resend held (the send must). A reversed
    order in the resend is caught by the first case, in the send by the second."""
    staff, first_ticket = committed_world
    second_ticket = await committed_ticket(committed)
    failed_id = await failed_reply(committed, staff, second_ticket, sender)

    def send() -> Any:
        return committed.client.post(
            reply_path(first_ticket.id), json={"body": REPLY}, headers=staff.headers
        )

    def resend() -> Any:
        return committed.client.post(
            f"{reply_path(second_ticket.id)}/{failed_id}/resend", headers=staff.headers
        )

    counted = SupportReplyRepository.count_attempts_by_staff_since
    holding, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def pause_the_first_count(self: SupportReplyRepository, *args: Any) -> int:
        nonlocal calls
        result = await counted(self, *args)
        calls += 1
        if calls == 1:  # the request that holds the staff lock, before it asks for the cap's
            holding.set()
            await release.wait()
        return result

    monkeypatch.setattr(
        SupportReplyRepository, "count_attempts_by_staff_since", pause_the_first_count
    )

    first, second = (send, resend) if held == "send" else (resend, send)
    held_request = asyncio.create_task(first())
    other_request: asyncio.Task[httpx.Response] | None = None
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        other_request = asyncio.create_task(second())
        async with asyncio.timeout(WAIT):
            # ASYNC110: the database's lock table is polled; it has no event to wait on.
            while await advisory_locks_waiting(committed) < 1:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    finally:
        release.set()
    started = [held_request] if other_request is None else [held_request, other_request]
    answers = await asyncio.wait_for(asyncio.gather(*started, return_exceptions=True), WAIT * 3)

    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    responses = [answer for answer in answers if isinstance(answer, httpx.Response)]
    by_name = {first.__name__: responses[0], second.__name__: responses[1]}
    assert [by_name[name].status_code for name in ("send", "resend")] == [201, 200]
    assert len(sender.sent) == 2  # the send's email and the resend's, once each


async def test_sends_and_resends_of_one_staff_member_at_once_all_get_through(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    """The same, as a crowd with nothing held: several sends and several resends of one member
    started together. Any reversed order deadlocks some of them within the second."""
    staff, _ = committed_world
    failed: list[tuple[uuid.UUID, uuid.UUID]] = []
    for _ in range(4):
        ticket = await committed_ticket(committed)
        failed.append((ticket.id, await failed_reply(committed, staff, ticket, sender)))
    sends = [
        committed.client.post(
            reply_path((await committed_ticket(committed)).id),
            json={"body": REPLY},
            headers=staff.headers,
        )
        for _ in range(4)
    ]
    resends = [
        committed.client.post(f"{reply_path(ticket_id)}/{reply_id}/resend", headers=staff.headers)
        for ticket_id, reply_id in failed
    ]

    answers = await asyncio.wait_for(
        asyncio.gather(*sends, *resends, return_exceptions=True), WAIT * 3
    )

    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    statuses = sorted(a.status_code for a in answers if isinstance(a, httpx.Response))
    assert statuses == [200] * 4 + [201] * 4
    assert len(sender.sent) == 8
