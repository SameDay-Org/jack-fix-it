"""The follow-ups of the staff replies' review (#818): SUPPORT_REPLY_TO is exactly one plain
address, checked at startup (N4), and all staff together are capped per rolling day below the
shared email account's quota (N2). The account deletion's order (N1) is in
test_support_reply_erasure_races.py."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.auth.models import RefreshToken
from app.modules.support.models import ReplyEmailStatus, SupportTicketReply
from app.modules.support.repository import SupportReplyRepository
from app.modules.users.models import User
from app.modules.users.types import UserRole
from tests.audit_helpers import make_staff
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, Committed, make_settings
from tests.job_world import JobWorld, Party, headers_for
from tests.test_support_replies_api import (
    REPLY,
    FakeSender,
    committed_ticket,
    committed_world,
    replies_of,
    reply,
    sender,
    visitor_ticket,
    world,
)

__all__ = ["committed_world", "sender", "world"]  # fixtures, used by name

CAP: Final = 3
PER_STAFF: Final = 2


@pytest.fixture
def settings() -> Settings:
    # The staff limit is under the cap, the ticket limit is out of the way: each refusal in these
    # tests comes from the limit the test names.
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_max_per_ticket=50,
        support_reply_daily_limit_per_staff=PER_STAFF,
        support_reply_daily_cap=CAP,
    )


# --- N4: SUPPORT_REPLY_TO is exactly one plain address ----------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "a@example.com, b@example.com",  # a list
        "a@example.com,b@example.com",
        "a@example.com; b@example.com",
        "a@example.com b@example.com",
        "Support <a@example.com>",  # a display name
        '"Support" <a@example.com>',
        "<a@example.com>",
        '"a,b"@example.com',  # a quoted local part that hides a comma
        "a@example.com\r\nBcc: victim@example.com",  # a header injection
        "a@example.com\nBcc: victim@example.com",
        "a@example.com\n",
        " a@example.com",
        "a@example.com ",
        "a@example.com (support)",  # a comment
        "support",  # no domain
        "support@",
        "@example.com",
        "a@b@example.com",
        "a@localhost",
        "a@exa mple.com",
    ],
)
def test_support_reply_to_must_be_exactly_one_plain_address(value: str) -> None:
    with pytest.raises(ValidationError, match="SUPPORT_REPLY_TO must be exactly one plain"):
        make_settings(support_reply_to=value)


@pytest.mark.parametrize(
    "value", ["support@johngotit.com", "help-775@example.com", "Help.Desk+jack@Example.COM"]
)
def test_support_reply_to_accepts_one_address(value: str) -> None:
    assert make_settings(support_reply_to=value).support_reply_to == value


def test_support_reply_to_default_is_one_address() -> None:
    assert make_settings().support_reply_to == "support@johngotit.com"


def test_support_reply_to_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPPORT_REPLY_TO", "a@example.com, b@example.com")
    with pytest.raises(ValidationError, match="SUPPORT_REPLY_TO"):
        make_settings()


def test_the_refusal_names_the_setting_and_not_the_value() -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(support_reply_to="Support <secret-mailbox@example.com>")
    [error] = [e for e in refused.value.errors() if e["loc"] == ("support_reply_to",)]
    assert "SUPPORT_REPLY_TO" in error["msg"]
    assert "secret-mailbox" not in error["msg"]


# --- N2: the global daily cap's setting --------------------------------------------------------


def test_the_daily_cap_defaults_under_the_free_plans_quota_and_comes_from_settings() -> None:
    defaults = make_settings()
    # The free Resend plan sends 100 a day; the public form's confirmations and the reset codes
    # share it, so the replies' cap plus the confirmations' cap stays under it.
    assert defaults.support_reply_daily_cap + defaults.support_public_confirmation_daily_cap < 100
    assert make_settings(support_reply_daily_cap=7).support_reply_daily_cap == 7


@pytest.mark.parametrize("value", [0, -1])
def test_the_daily_cap_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(support_reply_daily_cap=value)


# --- N2: the cap across staff -------------------------------------------------------------------


async def test_all_staff_together_are_capped_per_day(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    tickets = [(await visitor_ticket(db_session)).id for _ in range(5)]
    key = uuid.uuid4()

    assert (await reply(db_client, world.agent, tickets[0], key=key)).status_code == 201
    assert (await reply(db_client, world.agent, tickets[1])).status_code == 201
    assert (await reply(db_client, world.admin, tickets[2])).status_code == 201
    # The agent has sent their two; the admin has sent one. All three slots of the day are used.
    own_limit = await reply(db_client, world.agent, tickets[3])
    capped = await reply(db_client, world.admin, tickets[3])
    # A retry of the first, at the cap, still answers the first reply and sends nothing.
    retried = await reply(db_client, world.agent, tickets[0], key=key)

    assert (own_limit.status_code, own_limit.json()["error"]["code"]) == (429, "staff_reply_limit")
    assert (capped.status_code, capped.json()["error"]["code"]) == (
        429,
        "support_reply_daily_cap",
    )
    assert retried.status_code == 200
    assert len(sender.sent) == CAP
    assert await replies_of(db_session, tickets[3]) == []


async def test_a_reply_older_than_a_day_does_not_count_toward_the_daily_cap(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    old = [await visitor_ticket(db_session) for _ in range(CAP)]
    for ticket in old:
        db_session.add(
            SupportTicketReply(
                ticket_id=ticket.id,
                staff_user_id=world.admin.id,
                body="earlier",
                email_status=ReplyEmailStatus.SENT,
                created_at=datetime.now(UTC) - timedelta(days=1, minutes=1),
            )
        )
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == 201, response.text


async def test_a_refusal_at_the_cap_sends_no_email_and_logs_no_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    done = [await visitor_ticket(db_session) for _ in range(CAP)]
    for ticket in done:
        db_session.add(
            SupportTicketReply(
                ticket_id=ticket.id,
                staff_user_id=world.admin.id,
                body="earlier",
                email_status=ReplyEmailStatus.SENT,
            )
        )
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    with caplog.at_level("INFO"):
        response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == 429
    assert sender.sent == []
    assert "support_reply_daily_cap_reached" in caplog.text
    assert REPLY not in caplog.text


# --- N2: the cap is exact across staff under concurrency ---------------------------------------


async def _temporary_staff(committed: Committed) -> AsyncIterator[Party]:
    async with committed.sessions() as session:
        staff_id = await make_staff(
            session, email=f"extra-{uuid.uuid4().hex}@example.com", role=UserRole.AGENT
        )
    try:
        yield Party(staff_id, headers_for(staff_id, UserRole.AGENT))
    finally:
        async with committed.sessions() as session:
            await session.execute(
                delete(SupportTicketReply).where(SupportTicketReply.staff_user_id == staff_id)
            )
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id == staff_id))
            await session.execute(delete(User).where(User.id == staff_id))
            await session.commit()


@pytest.fixture
async def second_staff(committed: Committed) -> AsyncIterator[Party]:
    async for staff in _temporary_staff(committed):
        yield staff


@pytest.fixture
async def earlier_staff(committed: Committed) -> AsyncIterator[Party]:
    """Who sent the day's earlier replies: not one of the two that race."""
    async for staff in _temporary_staff(committed):
        yield staff


async def test_the_daily_cap_is_exact_across_staff_under_concurrency(
    committed: Committed,
    committed_world: tuple[Party, Any],
    second_staff: Party,
    earlier_staff: Party,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CAP - 1 replies exist; two DIFFERENT staff send to two tickets at once. Each has its own
    staff lock, so only the global lock keeps them apart: the first pauses right after it counted,
    long enough for the second to reach the lock; without it both see one free slot."""
    first_staff, first_ticket = committed_world
    tickets = [first_ticket, await committed_ticket(committed)]
    earlier = await committed_ticket(committed)  # the day's earlier replies, off the two
    async with committed.sessions() as session:
        session.add_all(
            SupportTicketReply(
                ticket_id=earlier.id,
                staff_user_id=earlier_staff.id,
                body=REPLY,
                email_status=ReplyEmailStatus.SENT,
            )
            for _ in range(CAP - 1)
        )
        await session.commit()
    counted = SupportReplyRepository.count_since
    first_counted, release = asyncio.Event(), asyncio.Event()
    counts = 0

    async def first_count_waits(self: SupportReplyRepository, *args: Any) -> int:
        nonlocal counts
        result = await counted(self, *args)
        counts += 1
        if counts == 1:  # the one that holds the global lock: it waits for the other to queue
            first_counted.set()
            await release.wait()
        return result

    monkeypatch.setattr(SupportReplyRepository, "count_since", first_count_waits)

    async def waiting_for_the_lock() -> int:
        async with committed.sessions() as session:
            return int(
                await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                    )
                )
                or 0
            )

    requests = [
        asyncio.create_task(
            committed.client.post(
                f"/v1/admin/support/tickets/{ticket.id}/replies",
                json={"body": REPLY},
                headers=staff.headers,
            )
        )
        for ticket, staff in zip(tickets, (first_staff, second_staff), strict=True)
    ]
    try:
        await asyncio.wait_for(first_counted.wait(), 10)
        async with asyncio.timeout(10):
            # ASYNC110: the database's lock table is polled; it has no event to wait on.
            while await waiting_for_the_lock() < 1:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    finally:
        release.set()
    answers = await asyncio.gather(*requests)

    assert sorted(r.status_code for r in answers) == [201, 429]
    assert {r.json()["error"]["code"] for r in answers if r.status_code == 429} == {
        "support_reply_daily_cap"
    }
    assert len(sender.sent) == 1
    async with committed.sessions() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(SupportTicketReply)
            .where(
                SupportTicketReply.staff_user_id.in_(
                    [first_staff.id, second_staff.id, earlier_staff.id]
                )
            )
        )
    assert total == CAP
