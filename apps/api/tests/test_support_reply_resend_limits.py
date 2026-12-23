"""A resend is an email like a first send (#829): the per-staff limit counts it, one reply gets a
bounded number of attempts, and a staff limit above the cap on all staff does not start.

The Vault's probe V3a (PR #828): with a provider that refuses for certain, one reply and 29
resends took the day's whole shared cap while the member's own count stood at 1, and another
member's reply got 429 `support_reply_daily_cap` for up to 24 hours."""

import asyncio
import uuid
from datetime import timedelta
from typing import Any, Final

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import EmailRefusedError
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction
from app.modules.support.models import ReplyEmailStatus, SupportTicket, SupportTicketReply
from app.modules.support.repository import EMAIL_ATTEMPT_ACTIONS, SupportReplyRepository
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, Committed, make_settings
from tests.job_world import JobWorld, Party
from tests.test_support_replies_api import (
    FakeSender,
    age_claim,
    committed_ticket,
    committed_world,
    failed_reply,
    replies_of,
    reply,
    reply_path,
    sender,
    unknown_reply,
    visitor_ticket,
    world,
)
from tests.test_support_reply_followups import DAY, plant_attempts

__all__ = ["committed_world", "sender", "world"]  # fixtures, used by name

PER_STAFF: Final = 4
CAP: Final = 8
ATTEMPTS: Final = 3


@pytest.fixture
def settings() -> Settings:
    # Not the defaults (10, 30 and 3): the limits come from settings. The ticket limit is out of
    # the way, so each refusal comes from the limit the test names.
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_max_per_ticket=50,
        support_reply_daily_limit_per_staff=PER_STAFF,
        support_reply_daily_cap=CAP,
        support_reply_max_attempts=ATTEMPTS,
    )


def resend_path(ticket_id: object, reply_id: object) -> str:
    return f"{reply_path(ticket_id)}/{reply_id}/resend"


async def emails_of(session: AsyncSession, staff_id: uuid.UUID) -> int:
    return await SupportReplyRepository(session).count_attempts_by_staff_since(staff_id, DAY)


async def code_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# --- (a) the per-staff limit counts resends -----------------------------------------------------


async def test_resends_stop_at_the_members_limit_and_another_member_still_gets_a_slot(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """V3a: a provider that refuses every email for certain. The agent sends one reply to each of
    two tickets and resends them. Before #829 the resends checked the cap on all staff only, and
    the agent went on to the cap (CAP) with their own count at 2; now their 4th email is refused
    and the admin's new reply is still sent."""
    first, second, third = [(await visitor_ticket(db_session)).id for _ in range(3)]
    sender.error = EmailRefusedError()  # a refusal (4xx): certain not to have been sent
    one = (await reply(db_client, world.agent, first)).json()["id"]
    two = (await reply(db_client, world.agent, second)).json()["id"]
    assert (
        await db_client.post(resend_path(first, one), headers=world.agent.headers)
    ).status_code == 200
    assert (
        await db_client.post(resend_path(second, two), headers=world.agent.headers)
    ).status_code == 200
    assert await emails_of(db_session, world.agent.id) == PER_STAFF
    sender.error = None
    sent_before = len(sender.sent)

    own_resend = await db_client.post(resend_path(first, one), headers=world.agent.headers)
    own_reply = await reply(db_client, world.agent, third)
    others = await reply(db_client, world.admin, third)

    assert await code_of(own_resend) == (429, "staff_reply_limit")
    assert await code_of(own_reply) == (429, "staff_reply_limit")
    assert others.status_code == 201, others.text
    assert len(sender.sent) == sent_before + 1  # only the admin's
    # The agent used PER_STAFF of the cap, not all of it; the admin's reply is the next slot.
    counted = await SupportReplyRepository(db_session).count_email_attempts_since(DAY)
    assert counted == PER_STAFF + 1 < CAP
    [stored] = await replies_of(db_session, first)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.FAILED, 2)


async def test_a_resend_that_hits_the_members_limit_changes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()
    first = await reply(db_client, world.agent, ticket_id)
    reply_id = first.json()["id"]
    await plant_attempts(db_session, world.agent.id, PER_STAFF - 1)
    before = await emails_of(db_session, world.agent.id)
    assert before == PER_STAFF

    refused = await db_client.post(resend_path(ticket_id, reply_id), headers=world.agent.headers)

    assert await code_of(refused) == (429, "staff_reply_limit")
    assert await emails_of(db_session, world.agent.id) == before  # no slot, no audit row
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.FAILED, 1)
    assert sender.sent == []


@pytest.mark.parametrize(
    ("age", "refused"),
    [(timedelta(hours=23, minutes=59), True), (timedelta(hours=24, minutes=1), False)],
    ids=["23h59_counts", "24h01_does_not"],
)
async def test_the_members_count_is_of_the_audit_rows_of_the_last_day(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    age: timedelta,
    refused: bool,
) -> None:
    """Both kinds of row count, a first send's and a resend's, and only for the last day."""
    await plant_attempts(db_session, world.agent.id, 2, age=age)
    await plant_attempts(
        db_session,
        world.agent.id,
        PER_STAFF - 2,
        age=age,
        action=AuditAction.SUPPORT_TICKET_REPLY_RESEND,
    )
    ticket = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, ticket.id)

    assert response.status_code == (429 if refused else 201), response.text
    if refused:
        assert response.json()["error"]["code"] == "staff_reply_limit"


async def test_the_members_count_ignores_other_members_and_other_actions(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    await plant_attempts(db_session, world.admin.id, PER_STAFF)  # another member's emails
    await plant_attempts(
        db_session, world.agent.id, PER_STAFF, action=AuditAction.SUPPORT_TICKET_SET_STATUS
    )
    ticket = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, ticket.id)

    assert response.status_code == 201, response.text


async def test_deleting_the_reply_rows_gives_no_slot_of_the_members_back(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The count is of the append-only audit rows: the erasable replies table is not it."""
    tickets = [(await visitor_ticket(db_session)).id for _ in range(PER_STAFF)]
    for ticket_id in tickets:
        assert (await reply(db_client, world.agent, ticket_id)).status_code == 201
    await db_session.execute(delete(SupportTicketReply))
    await db_session.commit()
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert await code_of(response) == (429, "staff_reply_limit")


async def test_two_resends_of_one_member_at_the_last_slot_send_once(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The resend path takes the staff lock the send path takes: the member has one email left;
    resends of two different replies run at once. Each pauses right after it counted, long
    enough for the other to count too: without the lock both see the free slot and both go.

    The count is of audit rows and the audit log is append-only (a committed row could never be
    deleted), so the audit writes are stood in for by a count, as in the other concurrency tests."""
    staff, first = committed_world
    other = await committed_ticket(committed)
    replies = [
        (first.id, await failed_reply(committed, staff, first, sender)),
        (other.id, await failed_reply(committed, staff, other, sender)),
    ]
    recorded = PER_STAFF - 1  # the day's earlier emails, and then each audit write of a send

    async def audit_stand_in(
        self: AuditService, staff_id: uuid.UUID, action: AuditAction, *args: object
    ) -> None:
        nonlocal recorded
        if action in EMAIL_ATTEMPT_ACTIONS:
            recorded += 1

    monkeypatch.setattr(AuditService, "record_staff_action", audit_stand_in)
    first_counted, release = asyncio.Event(), asyncio.Event()
    counts = 0

    async def first_count_waits(self: SupportReplyRepository, *args: Any) -> int:
        nonlocal counts
        result = recorded
        counts += 1
        if counts == 1:  # the one that holds the staff lock: it waits for the other to queue
            first_counted.set()
            await release.wait()
        return result

    monkeypatch.setattr(SupportReplyRepository, "count_attempts_by_staff_since", first_count_waits)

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
            committed.client.post(resend_path(ticket_id, reply_id), headers=staff.headers)
        )
        for ticket_id, reply_id in replies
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

    assert sorted(r.status_code for r in answers) == [200, 429]
    assert {r.json()["error"]["code"] for r in answers if r.status_code == 429} == {
        "staff_reply_limit"
    }
    assert len(sender.sent) == 1
    assert recorded == PER_STAFF


# --- (b) the attempts of one reply --------------------------------------------------------------


async def test_a_reply_gets_at_most_the_configured_attempts_and_the_next_resend_is_a_409(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()
    reply_id = (await reply(db_client, world.agent, ticket_id)).json()["id"]
    for _ in range(ATTEMPTS - 1):
        resent = await db_client.post(resend_path(ticket_id, reply_id), headers=world.agent.headers)
        assert resent.status_code == 200, resent.text
    sender.error = None
    used = await emails_of(db_session, world.agent.id)

    refused = await db_client.post(resend_path(ticket_id, reply_id), headers=world.agent.headers)

    assert await code_of(refused) == (409, "reply_attempt_limit")
    assert sender.sent == []  # nothing went out, although the provider would take it now
    assert await emails_of(db_session, world.agent.id) == used == ATTEMPTS  # takes no slot
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.FAILED, ATTEMPTS)


async def test_the_attempt_limit_is_per_reply(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """Another member's reply on the same ticket still has all its attempts, and a reply of the
    same member does too (while their own limit allows it)."""
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()
    used_up = (await reply(db_client, world.admin, ticket_id)).json()["id"]
    for _ in range(ATTEMPTS - 1):
        await db_client.post(resend_path(ticket_id, used_up), headers=world.admin.headers)
    other = (await reply(db_client, world.agent, ticket_id)).json()["id"]

    refused = await db_client.post(resend_path(ticket_id, used_up), headers=world.admin.headers)
    allowed = await db_client.post(resend_path(ticket_id, other), headers=world.agent.headers)

    assert await code_of(refused) == (409, "reply_attempt_limit")
    assert allowed.status_code == 200, allowed.text


async def test_a_confirmed_resend_of_an_unknown_reply_is_refused_at_the_attempt_limit(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """Confirming that a second copy is acceptable does not lift the limit: the 409 is the limit's
    and nothing is sent. The wait of an unknown outcome is kept: it is `unconfirmed` after."""
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    await db_session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.id == reply_id)
        .values(send_attempts=ATTEMPTS)
    )
    await age_claim(db_session, reply_id, timedelta(hours=1))
    await db_session.commit()

    refused = await db_client.post(
        resend_path(ticket_id, reply_id),
        json={"confirm_may_duplicate": True},
        headers=world.agent.headers,
    )

    assert await code_of(refused) == (409, "reply_attempt_limit")
    assert sender.sent == []
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (
        ReplyEmailStatus.UNCONFIRMED,
        ATTEMPTS,
    )


async def test_a_sent_reply_is_still_a_409_already_sent_not_an_attempt_limit(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    reply_id = (await reply(db_client, world.agent, ticket_id)).json()["id"]
    await db_session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.id == reply_id)
        .values(send_attempts=ATTEMPTS)
    )
    await db_session.commit()

    response = await db_client.post(resend_path(ticket_id, reply_id), headers=world.agent.headers)

    assert await code_of(response) == (409, "reply_already_sent")


# --- (d) startup: a member's limit is within the cap --------------------------------------------


@pytest.mark.parametrize(("per_staff", "cap"), [(31, 30), (11, 10), (2, 1)])
def test_a_staff_limit_above_the_cap_on_all_staff_does_not_start(per_staff: int, cap: int) -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(support_reply_daily_limit_per_staff=per_staff, support_reply_daily_cap=cap)

    message = str(refused.value)
    assert (
        "SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF must not be above SUPPORT_REPLY_DAILY_CAP" in message
    )
    assert "input_value" not in message  # names the settings, never a value


@pytest.mark.parametrize(("per_staff", "cap"), [(10, 10), (1, 1), (9, 10), (10, 30)])
def test_a_staff_limit_up_to_the_cap_starts(per_staff: int, cap: int) -> None:
    settings = make_settings(
        support_reply_daily_limit_per_staff=per_staff, support_reply_daily_cap=cap
    )

    assert settings.support_reply_daily_limit_per_staff == per_staff


def test_the_defaults_pass_the_check_and_the_attempt_limit_comes_from_settings() -> None:
    defaults = make_settings()

    assert defaults.support_reply_daily_limit_per_staff <= defaults.support_reply_daily_cap
    assert defaults.support_reply_max_attempts == 3
    with pytest.raises(ValidationError):
        make_settings(support_reply_max_attempts=0)
    assert make_settings(support_reply_max_attempts=5).support_reply_max_attempts == 5


# --- (f) a ticket with a stored non-ASCII address is unaffected -------------------------------


async def test_a_ticket_stored_with_a_non_ascii_address_can_still_be_answered(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The form's new rule is for new tickets only: nothing re-validates the stored address."""
    old = await visitor_ticket(db_session)
    old_id = old.id
    await db_session.execute(
        update(SupportTicket)
        .where(SupportTicket.id == old_id)
        .values(contact_email="\u00fcser.829@example.com")
    )
    await db_session.commit()

    response = await reply(db_client, world.agent, old_id)

    assert response.status_code == 201, response.text
    [email] = sender.sent
    assert email.to == "\u00fcser.829@example.com"
