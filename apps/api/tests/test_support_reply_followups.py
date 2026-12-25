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
from app.integrations.email import EmailRefusedError
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction
from app.modules.auth.models import RefreshToken
from app.modules.support.erasure import erase_messages
from app.modules.support.models import ReplyEmailStatus, SupportTicketReply
from app.modules.support.repository import EMAIL_ATTEMPT_ACTIONS, SupportReplyRepository
from app.modules.users.models import User
from app.modules.users.types import UserRole
from tests.audit_helpers import make_staff
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, Committed, make_settings
from tests.job_world import JobWorld, Party, headers_for
from tests.staff_helpers import revoke_all
from tests.test_support_replies_api import (
    REPLY,
    FakeSender,
    age_claim,
    committed_ticket,
    committed_world,
    replies_of,
    reply,
    reply_path,
    sender,
    unknown_reply,
    user_ticket,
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
    "value",
    [
        "j\u0430ck@example.com",  # a Cyrillic "a": a look-alike of another mailbox
        "\u00fcser@example.com",  # non-ASCII local part
        "user@exa\u0301mple.com",  # a combining mark in the domain
        "user@\u00e9xample.com",  # non-ASCII domain
        "a" * 65 + "@example.com",  # a local part over 64 characters
        "a" * 200 + "@example.com",
    ],
    ids=["look_alike", "umlaut", "combining_mark", "idn_domain", "local_65", "local_200"],
)
def test_support_reply_to_must_be_ascii_with_a_local_part_of_at_most_64(value: str) -> None:
    """#823 N3: operator-only, and the provider would fail the send rather than misdirect it, but
    a look-alike or an over-long local part is a typo or a mistake worth stopping at startup."""
    with pytest.raises(ValidationError, match="SUPPORT_REPLY_TO must be exactly one plain ASCII"):
        make_settings(support_reply_to=value)


def test_support_reply_to_accepts_a_local_part_of_exactly_64() -> None:
    value = "a" * 64 + "@example.com"

    assert make_settings(support_reply_to=value).support_reply_to == value


def test_the_refusal_of_a_non_ascii_address_does_not_print_it() -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(support_reply_to="s\u00e9cret-mailbox@example.com")
    [error] = [e for e in refused.value.errors() if e["loc"] == ("support_reply_to",)]
    assert "cret-mailbox" not in error["msg"]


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


def test_the_per_staff_default_is_5_and_below_the_global_cap() -> None:
    """#823 N1: one staff member (or a stolen staff session) cannot spend the day's whole cap
    alone; startup refuses a limit above the cap (#829). Both stay settings: the paid Resend plan
    raises them."""
    defaults = make_settings()

    assert defaults.support_reply_daily_limit_per_staff == 5
    assert defaults.support_reply_daily_limit_per_staff < defaults.support_reply_daily_cap
    assert (
        make_settings(support_reply_daily_limit_per_staff=7).support_reply_daily_limit_per_staff
        == 7
    )


def test_the_daily_cap_defaults_under_the_free_plans_quota_and_comes_from_settings() -> None:
    defaults = make_settings()
    # The free Resend plan sends 100 a day; the public form's confirmations and the reset codes
    # share it, so the replies' cap plus the confirmations' cap stays under it.
    assert defaults.support_reply_daily_cap + defaults.support_public_confirmation_daily_cap < 100
    # The free plan's daily budget (docs/railway.md): 20 replies + 15 confirmations leave 65 for
    # the password reset codes and the BDC alert.
    assert (defaults.support_reply_daily_cap, defaults.support_public_confirmation_daily_cap) == (
        20,
        15,
    )
    assert (
        100 - defaults.support_reply_daily_cap - defaults.support_public_confirmation_daily_cap
        == 65
    )
    # The confirmations' hourly cap is within their daily one, and each reply limit within its cap.
    assert defaults.support_public_confirmation_hourly_cap == 5
    assert (
        defaults.support_public_confirmation_hourly_cap
        <= defaults.support_public_confirmation_daily_cap
    )
    # A cap under the per-staff default needs a limit under it too (#829).
    lowered = make_settings(support_reply_daily_cap=7, support_reply_daily_limit_per_staff=7)
    assert lowered.support_reply_daily_cap == 7


@pytest.mark.parametrize("value", [0, -1])
def test_the_daily_cap_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(support_reply_daily_cap=value)


# --- N2: the cap across staff -------------------------------------------------------------------
#
# The cap counts the audit rows of the emails the replies sent (a first send's and each resend's):
# append-only, and an account deletion never touches them. The tests below plant such rows to set
# the day's count, and send for real (audit rows are written in the test's transaction).

DAY: Final = timedelta(days=1)


async def attempts_today(session: AsyncSession) -> int:
    return await SupportReplyRepository(session).count_email_attempts_since(DAY)


async def plant_attempts(
    session: AsyncSession,
    staff_id: uuid.UUID,
    count: int,
    *,
    age: timedelta = timedelta(0),
    action: AuditAction = AuditAction.SUPPORT_TICKET_REPLY,
) -> None:
    """`count` audit rows of a staff member's email attempts, `age` old (ids only, as the real
    ones: no text, no address)."""
    session.add_all(
        AuditLog(
            actor_user_id=staff_id,
            action=action.value,
            entity_type="support_ticket",
            entity_id=uuid.uuid4(),
            before={},
            after={},
            created_at=datetime.now(UTC) - age,
        )
        for _ in range(count)
    )
    await session.commit()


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


async def test_attempts_older_than_a_day_do_not_count_toward_the_daily_cap(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    await plant_attempts(db_session, world.admin.id, CAP, age=DAY + timedelta(minutes=1))
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == 201, response.text
    assert await attempts_today(db_session) == 1


@pytest.mark.parametrize(
    "action", [AuditAction.SUPPORT_TICKET_REPLY, AuditAction.SUPPORT_TICKET_REPLY_RESEND]
)
async def test_a_refusal_at_the_cap_sends_no_email_and_logs_no_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
    action: AuditAction,
) -> None:
    await plant_attempts(db_session, world.admin.id, CAP, action=action)
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    with caplog.at_level("INFO"):
        response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == 429
    assert sender.sent == []
    assert "support_reply_daily_cap_reached" in caplog.text
    assert REPLY not in caplog.text


# --- #823 N2: the REAL window constant ------------------------------------------------------
# DAY above is the test's own; these use literal hours, so a changed `DAILY_WINDOW` (23 or 25
# hours, say) fails here. 23h59 is inside the window, 24h01 outside, for both counts.


@pytest.mark.parametrize(
    ("age", "refused"),
    [
        (timedelta(hours=23, minutes=59), True),
        (timedelta(hours=24, minutes=1), False),
    ],
    ids=["23h59_counts", "24h01_does_not"],
)
async def test_the_global_cap_counts_attempts_in_a_window_of_exactly_a_day(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    age: timedelta,
    refused: bool,
) -> None:
    await plant_attempts(db_session, world.admin.id, CAP, age=age)
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == (429 if refused else 201), response.text


@pytest.mark.parametrize(
    ("age", "refused"),
    [
        (timedelta(hours=23, minutes=59), True),
        (timedelta(hours=24, minutes=1), False),
    ],
    ids=["23h59_counts", "24h01_does_not"],
)
async def test_a_staff_members_limit_counts_replies_in_a_window_of_exactly_a_day(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    age: timedelta,
    refused: bool,
) -> None:
    """The per-staff count reads the audit rows (#829) with the same constant as the global one.
    The rows are planted at the age (the audit log is append-only: they cannot be moved). The
    global count stays under its cap, so only the staff limit can refuse."""
    await plant_attempts(db_session, world.agent.id, PER_STAFF, age=age)
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == (429 if refused else 201), response.text
    if refused:
        assert response.json()["error"]["code"] == "staff_reply_limit"


async def test_attempts_of_the_last_day_count_toward_the_daily_cap(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """Rolling: an attempt 23 hours ago still holds its slot (the other test: 25 hours does not)."""
    await plant_attempts(db_session, world.admin.id, CAP, age=DAY - timedelta(hours=1))
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert (response.status_code, response.json()["error"]["code"]) == (
        429,
        "support_reply_daily_cap",
    )


async def test_other_audit_actions_are_not_email_attempts(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    await plant_attempts(
        db_session,
        world.admin.id,
        CAP + 2,
        action=AuditAction.SUPPORT_TICKET_SET_STATUS,
    )
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    assert (await reply(db_client, world.agent, fresh.id)).status_code == 201


async def test_a_resend_of_a_failed_reply_takes_a_slot(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The first send takes one, the resend a second, another reply the third: a resend at the cap
    is refused, sends nothing and changes nothing."""
    ticket, other = await visitor_ticket(db_session), await visitor_ticket(db_session)
    ticket_id, other_id = ticket.id, other.id
    sender.error = EmailRefusedError()  # a refusal (4xx): certain not to have been sent
    first = await reply(db_client, world.agent, ticket_id)
    assert (first.status_code, first.json()["email_status"]) == (201, "failed")
    resend_path = f"{reply_path(ticket_id)}/{first.json()['id']}/resend"
    assert await attempts_today(db_session) == 1

    resent = await db_client.post(resend_path, headers=world.agent.headers)

    assert (resent.status_code, resent.json()["email_status"]) == (200, "failed")
    assert await attempts_today(db_session) == 2
    sender.error = None
    assert (await reply(db_client, world.admin, other_id)).status_code == 201
    assert await attempts_today(db_session) == CAP
    sent_before = len(sender.sent)

    # The admin resends it: the agent's own limit (PER_STAFF, used) would refuse them first.
    refused = await db_client.post(resend_path, headers=world.admin.headers)

    assert (refused.status_code, refused.json()["error"]["code"]) == (
        429,
        "support_reply_daily_cap",
    )
    assert len(sender.sent) == sent_before
    assert await attempts_today(db_session) == CAP
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.FAILED, 2)


async def test_a_confirmed_new_attempt_of_an_unknown_reply_takes_a_slot(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    assert await attempts_today(db_session) == 1  # the unknown outcome keeps its slot
    await age_claim(db_session, reply_id, timedelta(hours=1))
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"

    confirmed = await db_client.post(
        path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )

    assert (confirmed.status_code, confirmed.json()["email_status"]) == (200, "sent")
    assert await attempts_today(db_session) == 2


async def test_a_confirmed_new_attempt_at_the_cap_is_refused_and_sends_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    await plant_attempts(db_session, world.admin.id, CAP - 1)
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    assert await attempts_today(db_session) == CAP
    await age_claim(db_session, reply_id, timedelta(hours=1))
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"

    refused = await db_client.post(
        path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )

    assert (refused.status_code, refused.json()["error"]["code"]) == (
        429,
        "support_reply_daily_cap",
    )
    assert sender.sent == []
    assert await attempts_today(db_session) == CAP
    [stored] = await replies_of(db_session, ticket_id)
    assert stored.send_attempts == 1  # no new claim, no new key


async def test_a_replay_and_a_refused_resend_take_no_slot(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    key = uuid.uuid4()
    first = await reply(db_client, world.agent, ticket_id, key=key)
    assert first.status_code == 201
    assert await attempts_today(db_session) == 1
    resend_path = f"{reply_path(ticket_id)}/{first.json()['id']}/resend"

    replayed = [await reply(db_client, world.agent, ticket_id, key=key) for _ in range(3)]
    already_sent = await db_client.post(resend_path, headers=world.agent.headers)

    assert [r.status_code for r in replayed] == [200, 200, 200]
    assert already_sent.status_code == 409  # reply_already_sent
    assert await attempts_today(db_session) == 1
    assert len(sender.sent) == 1

    # An unknown outcome that has not outlived its dispatch, and one that has but is not confirmed.
    unknown_ticket, unknown_id = await unknown_reply(db_client, db_session, world, sender)
    path = f"{reply_path(unknown_ticket)}/{unknown_id}/resend"
    assert await attempts_today(db_session) == 2
    assert (await db_client.post(path, headers=world.agent.headers)).status_code == 409
    await age_claim(db_session, unknown_id, timedelta(hours=1))
    assert (await db_client.post(path, headers=world.agent.headers)).status_code == 409
    assert await attempts_today(db_session) == 2


async def test_erasing_the_writers_account_gives_no_slot_back(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The replies of a deleted account are deleted with it; the slots they used are not."""
    mine = [await user_ticket(db_session, world.customer.id) for _ in range(CAP)]
    mine_ids = [ticket.id for ticket in mine]
    visitor = await visitor_ticket(db_session)
    visitor_id = visitor.id
    senders = [world.agent, world.agent, world.admin]
    for ticket_id, staff in zip(mine_ids, senders, strict=True):
        assert (await reply(db_client, staff, ticket_id)).status_code == 201
    assert await attempts_today(db_session) == CAP

    await erase_messages(db_session, world.customer.id)
    await db_session.commit()

    for ticket_id in mine_ids:
        assert await replies_of(db_session, ticket_id) == []
    assert await attempts_today(db_session) == CAP
    capped = await reply(db_client, world.admin, visitor_id)
    assert (capped.status_code, capped.json()["error"]["code"]) == (
        429,
        "support_reply_daily_cap",
    )
    assert len(sender.sent) == CAP


async def test_the_slots_of_the_reply_rows_are_not_what_is_counted(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """Reply rows without an audit row (a deleted account's, or old ones) take no slot: only the
    attempts the audit log recorded do."""
    ticket = await visitor_ticket(db_session)
    db_session.add_all(
        SupportTicketReply(
            ticket_id=ticket.id,
            staff_user_id=world.admin.id,
            body="earlier",
            email_status=ReplyEmailStatus.SENT,
        )
        for _ in range(CAP + 1)
    )
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    assert (await reply(db_client, world.agent, fresh.id)).status_code == 201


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
            await revoke_all(session, staff_id)
            await session.execute(delete(User).where(User.id == staff_id))
            await session.commit()


@pytest.fixture
async def second_staff(committed: Committed) -> AsyncIterator[Party]:
    async for staff in _temporary_staff(committed):
        yield staff


async def test_the_daily_cap_is_exact_across_staff_under_concurrency(
    committed: Committed,
    committed_world: tuple[Party, Any],
    second_staff: Party,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CAP - 1 attempts exist; two DIFFERENT staff send to two tickets at once. Each has its own
    staff lock, so only the global lock keeps them apart: the first pauses right after it counted,
    long enough for the second to reach the lock; without it both see one free slot.

    The audit log is append-only: a committed row could never be deleted, so the audit writes are
    stood in for by a count (committed_world records none), added to what the log holds."""
    first_staff, first_ticket = committed_world
    tickets = [first_ticket, await committed_ticket(committed)]
    recorded = CAP - 1  # the day's earlier attempts, and then each audit write of a send
    real_count = SupportReplyRepository.count_email_attempts_since

    async def audit_stand_in(
        self: AuditService, staff_id: uuid.UUID, action: AuditAction, *args: object
    ) -> None:
        nonlocal recorded
        if action in EMAIL_ATTEMPT_ACTIONS:  # the status change's row is not an email
            recorded += 1

    monkeypatch.setattr(AuditService, "record_staff_action", audit_stand_in)
    first_counted, release = asyncio.Event(), asyncio.Event()
    counts = 0

    async def first_count_waits(self: SupportReplyRepository, *args: Any) -> int:
        nonlocal counts
        result = await real_count(self, *args) + recorded
        counts += 1
        if counts == 1:  # the one that holds the global lock: it waits for the other to queue
            first_counted.set()
            await release.wait()
        return result

    monkeypatch.setattr(SupportReplyRepository, "count_email_attempts_since", first_count_waits)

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
    assert recorded == CAP
    async with committed.sessions() as session:
        stored = await session.scalar(
            select(func.count())
            .select_from(SupportTicketReply)
            .where(SupportTicketReply.staff_user_id.in_([first_staff.id, second_staff.id]))
        )
    assert stored == 1
