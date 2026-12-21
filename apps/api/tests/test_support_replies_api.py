"""Staff answer a support ticket by email (#775): POST /v1/admin/support/tickets/{id}/replies and
its resend, the replies in the ticket's detail, the reply count in the list. The email is a fake
sender; the committed-session tests prove the order (reply committed, then email) and the
retries."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import delete, func, literal, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.integrations.email import (
    EmailRefusedError,
    EmailUnavailableError,
    ResendEmailSender,
    get_email_sender,
)
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.auth.models import RefreshToken
from app.modules.support import repository as repository_module
from app.modules.support.erasure import erase_messages
from app.modules.support.models import (
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketReply,
    TicketRole,
    TicketStatus,
    TicketTopic,
)
from app.modules.support.replies import SupportReplyService
from app.modules.support.repository import Claim, SupportReplyRepository
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT, UserRole
from app.observability import JsonFormatter
from tests.audit_helpers import make_staff
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, Committed, make_settings
from tests.job_world import JobWorld, Party, build_world, headers_for
from tests.test_support_public_tickets_api import body as public_body
from tests.test_support_public_tickets_api import visitor

STAFF: Final = "/v1/admin/support/tickets"
PUBLIC: Final = "/v1/support/public-tickets"
# Not the defaults (20 and 100), so the tests prove the values come from settings.
REPLY_TO: Final = "help-775@example.com"
PER_TICKET: Final = 3
PER_DAY: Final = 5
SENTINEL: Final = "zq775-reply-sentinel"
REPLY: Final = f"Thanks for writing {SENTINEL}. We reset your sign-in; try it again."
VISITOR_NAME: Final = "Ana Lima-zq775"
VISITOR_EMAIL: Final = "ana.lima.775@example.com"
WRITER_MESSAGE: Final = "My app keeps closing zq775-ticket-sentinel."


@dataclass
class SentEmail:
    to: str
    subject: str
    text: str
    html: str
    key: str | None
    reply_to: str | None


@dataclass
class FakeSender:
    sent: list[SentEmail] = field(default_factory=list)
    error: Exception | None = None
    on_send: Any = None  # an async hook called with each message before it is accepted
    send_budget_seconds: float = 0.0  # a fake answers at once: no time of its own

    async def send(
        self,
        to: str,
        subject: str,
        text: str,
        html: str,
        *,
        idempotency_key: str | None = None,
        reply_to: str | None = None,
    ) -> None:
        if self.on_send is not None:
            await self.on_send()
        if self.error is not None:
            raise self.error
        self.sent.append(SentEmail(to, subject, text, html, idempotency_key, reply_to))


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_to=REPLY_TO,
        support_reply_max_per_ticket=PER_TICKET,
        support_reply_daily_limit_per_staff=PER_DAY,
    )


@pytest.fixture
def sender(app: FastAPI) -> Iterator[FakeSender]:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


async def visitor_ticket(
    session: AsyncSession,
    *,
    topic: TicketTopic = TicketTopic.ACCOUNT,
    status: TicketStatus = TicketStatus.OPEN,
    locale: str | None = None,
    name: str = VISITOR_NAME,
) -> SupportTicket:
    ticket = SupportTicket(
        user_id=None,
        role=TicketRole.VISITOR,
        topic=topic,
        message=WRITER_MESSAGE,
        contact_name=name,
        contact_email=VISITOR_EMAIL,
        contact_locale=locale,
    )
    return await _stored(session, ticket, status)


async def user_ticket(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    role: TicketRole = TicketRole.CUSTOMER,
    topic: TicketTopic = TicketTopic.PAYMENT,
    status: TicketStatus = TicketStatus.OPEN,
) -> SupportTicket:
    ticket = SupportTicket(user_id=user_id, role=role, topic=topic, message=WRITER_MESSAGE)
    return await _stored(session, ticket, status)


async def _stored(
    session: AsyncSession, ticket: SupportTicket, status: TicketStatus
) -> SupportTicket:
    if status is not TicketStatus.OPEN:
        ticket.status = status
        ticket.closed_at = datetime.now(UTC) if status is TicketStatus.CLOSED else None
    session.add(ticket)
    await session.commit()
    return ticket


# What the service is configured with: the window a same-key retry is trusted for, and the margin
# it keeps on top of one send's budget. Boundary tests are written against these, not 24 hours.
WINDOW: Final = timedelta(seconds=make_settings().support_reply_dedup_window_seconds)
MARGIN: Final = timedelta(seconds=make_settings().support_reply_dispatch_margin_seconds)


def reply_path(ticket_id: object) -> str:
    return f"{STAFF}/{ticket_id}/replies"


async def reply(
    client: httpx.AsyncClient,
    party: Party,
    ticket_id: object,
    text: str = REPLY,
    *,
    key: uuid.UUID | None = None,
    **extra: Any,
) -> httpx.Response:
    headers = dict(party.headers)
    if key is not None:
        headers["Idempotency-Key"] = str(key)
    return await client.post(reply_path(ticket_id), json={"body": text, **extra}, headers=headers)


async def replies_of(session: AsyncSession, ticket_id: object) -> list[SupportTicketReply]:
    statement = (
        select(SupportTicketReply)
        .where(SupportTicketReply.ticket_id == ticket_id)
        .order_by(SupportTicketReply.created_at, SupportTicketReply.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def status_of(session: AsyncSession, ticket_id: object) -> TicketStatus:
    statement = (
        select(SupportTicket.status)
        .where(SupportTicket.id == ticket_id)
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(statement)).one()


async def audit_of(session: AsyncSession, ticket_id: object) -> list[AuditLog]:
    statement = (
        select(AuditLog).where(AuditLog.entity_id == ticket_id).order_by(AuditLog.created_at)
    )
    return list((await session.scalars(statement)).all())


def logged(caplog: pytest.LogCaptureFixture) -> str:
    formatter = JsonFormatter()
    return "\n".join(formatter.format(record) for record in caplog.records)


# --- Sending --------------------------------------------------------------------------------


async def test_staff_reply_sends_one_email_to_visitor_contact(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id

    response = await reply(db_client, world.agent, ticket_id)

    assert response.status_code == 201, response.text
    answer = response.json()
    assert set(answer) == {
        "id",
        "body",
        "staff_first_name",
        "staff_role",
        "created_at",
        "email_status",
        "ticket_status",
    }
    assert (answer["body"], answer["staff_role"]) == (REPLY, "agent")
    assert (answer["email_status"], answer["ticket_status"]) == ("sent", "in_progress")
    [message] = sender.sent
    assert message.to == VISITOR_EMAIL
    assert message.reply_to == REPLY_TO
    assert message.subject == "Re: Your account"
    assert REPLY in message.text
    assert message.key == f"support-ticket-reply:{answer['id']}:1"
    # No id, no staff address, nothing the writer typed.
    for leak in (str(ticket_id), answer["id"], str(world.agent.id), VISITOR_NAME, WRITER_MESSAGE):
        assert leak not in message.text
        assert leak not in message.html
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.body, stored.email_status, stored.staff_user_id) == (
        REPLY,
        ReplyEmailStatus.SENT,
        world.agent.id,
    )
    assert await status_of(db_session, ticket_id) is TicketStatus.IN_PROGRESS


async def test_staff_reply_to_app_user_uses_account_email_and_locale(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await user_ticket(db_session, world.customer.id, topic=TicketTopic.PAYMENT)
    await db_session.execute(update(User).where(User.id == world.customer.id).values(locale="es"))
    account = await db_session.scalar(select(User.email).where(User.id == world.customer.id))
    await db_session.commit()

    response = await reply(db_client, world.admin, ticket.id)

    assert response.status_code == 201, response.text
    assert response.json()["staff_role"] == "admin"
    [message] = sender.sent
    assert message.to == account
    assert message.subject == "Re: Un pago"
    assert "Sobre: Un pago" in message.text
    assert message.reply_to == REPLY_TO


async def test_a_visitor_gets_the_reply_in_the_language_of_the_page_they_wrote_from(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    created = await db_client.post(
        PUBLIC,
        json=public_body(locale="es", email=VISITOR_EMAIL, topic="job"),
        headers=visitor("203.0.113.75"),
    )
    assert created.status_code == 201, created.text
    ticket_id = created.json()["id"]
    sender.sent.clear()  # the confirmation

    response = await reply(db_client, world.agent, ticket_id)

    assert response.status_code == 201, response.text
    [message] = sender.sent
    assert message.subject == "Re: Un trabajo"
    stored = await db_session.scalar(
        select(SupportTicket.contact_locale)
        .where(SupportTicket.id == uuid.UUID(ticket_id))
        .execution_options(populate_existing=True)
    )
    assert stored == "es"


async def test_a_visitor_ticket_without_a_stored_language_is_answered_in_english(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session, topic=TicketTopic.SAFETY, locale=None)

    response = await reply(db_client, world.agent, ticket.id)

    assert response.status_code == 201, response.text
    assert sender.sent[0].subject == "Re: Safety"


async def test_reply_requires_staff(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id

    customer = await reply(db_client, world.customer, ticket_id)
    pro = await reply(db_client, world.pro, ticket_id)
    nobody = await db_client.post(reply_path(ticket_id), json={"body": REPLY})
    resend = await db_client.post(f"{reply_path(ticket_id)}/{uuid.uuid4()}/resend")

    assert [customer.status_code, pro.status_code, nobody.status_code] == [403, 403, 401]
    assert resend.status_code == 401
    assert sender.sent == []
    assert await replies_of(db_session, ticket_id) == []
    assert await status_of(db_session, ticket_id) is TicketStatus.OPEN


async def test_reply_unknown_ticket_404(
    db_client: httpx.AsyncClient, world: JobWorld, sender: FakeSender
) -> None:
    unknown = await reply(db_client, world.agent, uuid.uuid4())
    not_a_uuid = await reply(db_client, world.agent, "not-a-uuid")

    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "ticket_not_found")
    assert not_a_uuid.status_code == 422
    assert sender.sent == []


@pytest.mark.parametrize(
    "payload",
    [
        {"body": ""},
        {"body": "   \n\t "},
        {"body": "x" * 2001},
        {"body": "hello", "extra": 1},
        {"body": "nul \x00 byte"},
        {"body": 7},
        {},
    ],
    ids=["empty", "blank", "2001", "extra_field", "nul", "not_text", "missing"],
)
async def test_reply_body_validation_422(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    payload: dict[str, Any],
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id

    response = await db_client.post(
        reply_path(ticket_id), json=payload, headers=world.agent.headers
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert sender.sent == []
    assert await replies_of(db_session, ticket_id) == []


async def test_a_reply_of_exactly_2000_characters_is_kept_trimmed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)

    response = await reply(db_client, world.agent, ticket.id, f"  {'y' * 2000}\n")

    assert response.status_code == 201, response.text
    assert response.json()["body"] == "y" * 2000


async def test_reply_idempotency_key_replays_without_second_email(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    other = await visitor_ticket(db_session)
    ticket_id, other_id = ticket.id, other.id
    key = uuid.uuid4()

    first = await reply(db_client, world.agent, ticket_id, key=key)
    again = await reply(db_client, world.agent, ticket_id, key=key)
    another_text = await reply(db_client, world.agent, ticket_id, "Something else", key=key)
    another_ticket = await reply(db_client, world.agent, other_id, key=key)
    bad_key = await db_client.post(
        reply_path(ticket_id),
        json={"body": REPLY},
        headers={**world.agent.headers, "Idempotency-Key": "not-a-uuid"},
    )

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json()
    assert (another_text.status_code, another_ticket.status_code) == (409, 409)
    assert another_text.json()["error"]["code"] == "idempotency_key_reused"
    assert bad_key.status_code == 422
    assert len(sender.sent) == 1
    assert len(await replies_of(db_session, ticket_id)) == 1
    assert await replies_of(db_session, other_id) == []
    # The key is the staff member's: another one's is never a conflict.
    theirs = await reply(db_client, world.admin, ticket_id, key=key)
    assert theirs.status_code == 201
    assert len(sender.sent) == 2


async def test_provider_failure_stores_failed_and_resend_flips_to_sent(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()  # a refusal (4xx): certain not to have been sent

    first = await reply(db_client, world.agent, ticket_id)

    assert first.status_code == 201, first.text
    assert (first.json()["email_status"], first.json()["ticket_status"]) == (
        "failed",
        "in_progress",
    )
    reply_id = first.json()["id"]
    [stored] = await replies_of(db_session, ticket_id)
    assert stored.email_status is ReplyEmailStatus.FAILED
    resend_path = f"{reply_path(ticket_id)}/{reply_id}/resend"
    # A try that fails again leaves it failed, and is a new try for the provider.
    still = await db_client.post(resend_path, headers=world.agent.headers)
    assert (still.status_code, still.json()["email_status"]) == (200, "failed")

    sender.error = None
    sent = await db_client.post(resend_path, headers=world.admin.headers)

    assert (sent.status_code, sent.json()["email_status"]) == (200, "sent")
    [message] = sender.sent
    assert message.to == VISITOR_EMAIL
    assert REPLY in message.text
    assert message.key == f"support-ticket-reply:{reply_id}:3"
    assert (await replies_of(db_session, ticket_id))[0].email_status is ReplyEmailStatus.SENT
    actions = [row.action for row in await audit_of(db_session, ticket_id)]
    assert actions.count("support_ticket.reply") == 1
    assert actions.count("support_ticket.reply_resend") == 2


async def test_a_lost_answer_leaves_the_reply_sending_and_resend_waits_then_reuses_the_key(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The provider may have accepted a message whose answer was lost: that is not `failed`.
    Resend is refused (409 `reply_sending`) until the claim is older than the timeout, and then
    sends under the SAME provider key, so the provider sends the message once."""
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailUnavailableError()  # not a 4xx: no certainty either way

    first = await reply(db_client, world.agent, ticket_id)

    assert (first.status_code, first.json()["email_status"]) == (201, "sending")
    reply_id = first.json()["id"]
    resend_path = f"{reply_path(ticket_id)}/{reply_id}/resend"
    sender.error = None
    too_soon = await db_client.post(resend_path, headers=world.agent.headers)
    assert (too_soon.status_code, too_soon.json()["error"]["code"]) == (409, "reply_sending")
    assert sender.sent == []

    await db_session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.id == uuid.UUID(reply_id))
        .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
    )
    later = await db_client.post(resend_path, headers=world.agent.headers)

    assert (later.status_code, later.json()["email_status"]) == (200, "sent")
    [message] = sender.sent
    assert message.key == f"support-ticket-reply:{reply_id}:1"  # the same attempt: deduplicated
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.SENT, 1)


async def test_an_outcome_counts_only_for_its_own_claim(
    db_session: AsyncSession, world: JobWorld
) -> None:
    """Every write of a try's outcome is a compare-and-set on the exact claim (attempt AND token):
    the answer of an older claim, of the same attempt or an earlier one, is dropped and changes
    nothing; the current claim's answer is recorded."""
    ticket = await visitor_ticket(db_session)
    repository = SupportReplyRepository(db_session)
    stored = await repository.add(
        SupportTicketReply(
            ticket_id=ticket.id,
            staff_user_id=world.agent.id,
            body=REPLY,
            email_status=ReplyEmailStatus.SENDING,
        )
    )
    reply_id = stored.id
    first = Claim(attempt=1, seq=1)  # the first send
    retry = await repository.claim_attempt(reply_id, first, new_attempt=False)
    assert retry == Claim(attempt=1, seq=2)  # the SAME attempt, a NEW claim

    async def status() -> ReplyEmailStatus:
        return (await replies_of(db_session, ticket.id))[0].email_status

    # The first send's answers, late, whatever they say: dropped.
    assert not await repository.finish_attempt(reply_id, first, ReplyEmailStatus.FAILED)
    assert not await repository.finish_attempt(reply_id, first, ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.SENDING
    # A claim that never existed: dropped.
    assert not await repository.finish_attempt(reply_id, Claim(1, 9), ReplyEmailStatus.SENT)
    assert not await repository.finish_attempt(reply_id, Claim(2, 2), ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.SENDING
    # A claim decided on a stale read does not take effect either.
    assert await repository.claim_attempt(reply_id, first, new_attempt=True) is None
    assert not await repository.mark_unconfirmed(reply_id, first)
    assert await status() is ReplyEmailStatus.SENDING
    # The current claim's answer is recorded, once.
    assert await repository.finish_attempt(reply_id, retry, ReplyEmailStatus.FAILED)
    assert await status() is ReplyEmailStatus.FAILED
    assert not await repository.finish_attempt(reply_id, retry, ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.FAILED  # `sent` never overwrites a `failed`

    # A new attempt is a new claim again; the answer of attempt 1 never touches it.
    second = await repository.claim_attempt(reply_id, retry, new_attempt=True)
    assert second == Claim(attempt=2, seq=3)
    assert not await repository.finish_attempt(reply_id, retry, ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.SENDING
    # Moved to `unconfirmed` while its answer was on the way, the claim's own delivery still counts.
    assert await repository.mark_unconfirmed(reply_id, second)
    assert await repository.finish_attempt(reply_id, second, ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.SENT
    assert not await repository.finish_attempt(reply_id, second, ReplyEmailStatus.FAILED)
    assert await status() is ReplyEmailStatus.SENT


async def test_resend_of_sent_reply_409(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    other = await visitor_ticket(db_session)
    other_id = other.id
    sent = await reply(db_client, world.agent, ticket_id)
    reply_id = sent.json()["id"]

    again = await db_client.post(
        f"{reply_path(ticket_id)}/{reply_id}/resend", headers=world.agent.headers
    )
    unknown = await db_client.post(
        f"{reply_path(ticket_id)}/{uuid.uuid4()}/resend", headers=world.agent.headers
    )
    elsewhere = await db_client.post(
        f"{reply_path(other_id)}/{reply_id}/resend", headers=world.agent.headers
    )

    assert (again.status_code, again.json()["error"]["code"]) == (409, "reply_already_sent")
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "reply_not_found")
    assert elsewhere.status_code == 404
    assert len(sender.sent) == 1


async def test_reply_to_closed_ticket_keeps_it_closed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session, status=TicketStatus.CLOSED)
    ticket_id = ticket.id

    response = await reply(db_client, world.agent, ticket_id)

    assert response.status_code == 201, response.text
    assert response.json()["ticket_status"] == "closed"
    assert await status_of(db_session, ticket_id) is TicketStatus.CLOSED
    assert len(sender.sent) == 1
    actions = [row.action for row in await audit_of(db_session, ticket_id)]
    assert actions == ["support_ticket.reply"]


async def test_a_reply_moves_only_an_open_ticket_and_audits_the_move(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    working = await visitor_ticket(db_session, status=TicketStatus.IN_PROGRESS)
    ticket_id, working_id = ticket.id, working.id

    first = await reply(db_client, world.agent, ticket_id)
    second = await reply(db_client, world.agent, working_id)

    assert (first.json()["ticket_status"], second.json()["ticket_status"]) == (
        "in_progress",
        "in_progress",
    )
    moved = await audit_of(db_session, ticket_id)
    assert [row.action for row in moved] == [
        "support_ticket.set_status",
        "support_ticket.reply",
    ]
    assert (moved[0].before, moved[0].after) == (
        {"status": "open"},
        {"status": "in_progress"},
    )
    assert [row.action for row in await audit_of(db_session, working_id)] == [
        "support_ticket.reply"
    ]


async def test_audit_rows_name_the_ids_and_never_the_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sent = await reply(db_client, world.agent, ticket_id)

    rows = await audit_of(db_session, ticket_id)

    reply_row = next(row for row in rows if row.action == "support_ticket.reply")
    assert reply_row.actor_user_id == world.agent.id
    assert reply_row.after == {"reply_id": sent.json()["id"]}
    assert SENTINEL not in " ".join(f"{row.before}{row.after}{row.reason}" for row in rows)


async def test_reply_to_deleted_account_ticket_409_no_recipient(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    ticket_id = ticket.id
    await UserService(db_session).anonymise(world.customer.id)
    await db_session.commit()

    response = await reply(db_client, world.agent, ticket_id)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "no_recipient")
    assert sender.sent == []
    assert await replies_of(db_session, ticket_id) == []
    assert await status_of(db_session, ticket_id) is TicketStatus.OPEN


async def test_reply_limits_per_ticket_and_per_staff_day_429(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    busy = await visitor_ticket(db_session)
    tickets = [(await visitor_ticket(db_session)).id for _ in range(PER_DAY)]
    busy_id = busy.id
    key = uuid.uuid4()

    for number in range(PER_TICKET):
        first = await reply(db_client, world.agent, busy_id, key=key if number == 0 else None)
        assert first.status_code == 201
    over_ticket = await reply(db_client, world.admin, busy_id)
    # A retry of the first, at the limit, still answers the first reply.
    retried = await reply(db_client, world.agent, busy_id, key=key)
    for ticket_id in tickets[: PER_DAY - PER_TICKET]:
        assert (await reply(db_client, world.agent, ticket_id)).status_code == 201
    over_day = await reply(db_client, world.agent, tickets[-1])
    other_staff = await reply(db_client, world.admin, tickets[-1])

    assert (over_ticket.status_code, over_ticket.json()["error"]["code"]) == (
        429,
        "ticket_reply_limit",
    )
    assert retried.status_code == 200
    assert (over_day.status_code, over_day.json()["error"]["code"]) == (429, "staff_reply_limit")
    assert other_staff.status_code == 201
    assert len(sender.sent) == PER_DAY + 1
    assert len(await replies_of(db_session, tickets[-1])) == 1


async def test_a_reply_older_than_a_day_does_not_count_toward_the_daily_limit(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    old = [await visitor_ticket(db_session) for _ in range(PER_DAY)]
    for ticket in old:
        db_session.add(
            SupportTicketReply(
                ticket_id=ticket.id,
                staff_user_id=world.agent.id,
                body="earlier",
                email_status=ReplyEmailStatus.SENT,
                created_at=datetime.now(UTC) - timedelta(days=1, minutes=1),
            )
        )
    fresh = await visitor_ticket(db_session)
    await db_session.commit()

    response = await reply(db_client, world.agent, fresh.id)

    assert response.status_code == 201, response.text


# --- Privacy and headers ---------------------------------------------------------------------


async def test_reply_body_and_address_never_logged(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()

    failed = await reply(db_client, world.agent, ticket_id)
    sender.error = None
    resent = await db_client.post(
        f"{reply_path(ticket_id)}/{failed.json()['id']}/resend", headers=world.agent.headers
    )
    await reply(db_client, world.agent, ticket_id, key=uuid.uuid4())

    assert resent.status_code == 200
    text = logged(caplog).lower()
    for leak in (SENTINEL, VISITOR_EMAIL, VISITOR_NAME, "ana.lima.775", WRITER_MESSAGE):
        assert leak.lower() not in text
    assert "support_reply_created" in text
    assert failed.json()["id"] in text


async def test_header_injection_in_topic_or_name_cannot_reach_headers(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    evil = "Ana\r\nBcc: attacker@example.com"
    ticket = await visitor_ticket(db_session, name=evil, topic=TicketTopic.OTHER)
    staff_text = "Line one\r\nBcc: attacker@example.com\r\n\r\n<script>alert(1)</script> & more"

    response = await reply(db_client, world.agent, ticket.id, staff_text)

    assert response.status_code == 201, response.text
    [message] = sender.sent
    for header in (message.to, message.subject, message.reply_to or ""):
        assert "\r" not in header
        assert "\n" not in header
    assert message.subject == "Re: Your message"
    assert (message.to, message.reply_to) == (VISITOR_EMAIL, REPLY_TO)
    # The staff text is the body, as plain text: escaped in the HTML, never raw.
    assert "Bcc: attacker@example.com" in message.text
    assert "<script>" not in message.html
    assert "&lt;script&gt;" in message.html
    assert "attacker" not in evil.split("\r\n")[0]
    assert "Ana" not in message.text


# --- Reading ---------------------------------------------------------------------------------


async def test_ticket_detail_lists_replies_and_list_has_reply_count(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    answered = await visitor_ticket(db_session)
    quiet = await visitor_ticket(db_session)
    answered_id, quiet_id = answered.id, quiet.id
    first = await reply(db_client, world.agent, answered_id, "First answer")
    second = await reply(db_client, world.admin, answered_id, "Second answer")
    # One transaction here, one now(): each real reply has its own time.
    await db_session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.id == uuid.UUID(first.json()["id"]))
        .values(created_at=datetime.now(UTC) - timedelta(hours=1))
    )
    await db_session.commit()

    detail = await db_client.get(f"{STAFF}/{answered_id}", headers=world.agent.headers)
    listed = await db_client.get(STAFF, headers=world.agent.headers)
    untouched = await db_client.get(f"{STAFF}/{quiet_id}", headers=world.agent.headers)

    body = detail.json()
    assert [r["body"] for r in body["replies"]] == ["First answer", "Second answer"]
    assert [r["staff_role"] for r in body["replies"]] == ["agent", "admin"]
    assert [r["id"] for r in body["replies"]] == [first.json()["id"], second.json()["id"]]
    assert body["last_reply_at"] == body["replies"][-1]["created_at"]
    assert body["reply_count"] == 2
    counts = {item["id"]: item["reply_count"] for item in listed.json()["items"]}
    assert counts == {str(answered_id): 2, str(quiet_id): 0}
    assert all("replies" not in item for item in listed.json()["items"])
    assert untouched.json()["replies"] == []
    assert untouched.json()["last_reply_at"] is None


async def test_the_detail_keeps_the_newest_hundred_replies(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    start = datetime.now(UTC) - timedelta(days=3)
    db_session.add_all(
        SupportTicketReply(
            ticket_id=ticket_id,
            staff_user_id=world.agent.id,
            body=f"reply {number:03d}",
            email_status=ReplyEmailStatus.SENT,
            created_at=start + timedelta(minutes=number),
        )
        for number in range(105)
    )
    await db_session.commit()

    detail = await db_client.get(f"{STAFF}/{ticket_id}", headers=world.agent.headers)

    bodies = [r["body"] for r in detail.json()["replies"]]
    assert len(bodies) == 100
    assert bodies[0] == "reply 005"
    assert bodies[-1] == "reply 104"
    assert detail.json()["reply_count"] == 105


# --- Erasure ---------------------------------------------------------------------------------


async def test_account_erasure_removes_the_replies_on_the_users_tickets(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    mine = await user_ticket(db_session, world.customer.id)
    theirs = await user_ticket(db_session, world.other_customer.id)
    visitors = await visitor_ticket(db_session)
    mine_id, theirs_id, visitors_id = mine.id, theirs.id, visitors.id
    for ticket_id in (mine_id, theirs_id, visitors_id):
        assert (await reply(db_client, world.agent, ticket_id)).status_code == 201

    await erase_messages(db_session, world.customer.id)
    await db_session.commit()

    assert await replies_of(db_session, mine_id) == []
    assert len(await replies_of(db_session, theirs_id)) == 1
    assert len(await replies_of(db_session, visitors_id)) == 1
    erased = await db_session.scalar(
        select(SupportTicket.message)
        .where(SupportTicket.id == mine_id)
        .execution_options(populate_existing=True)
    )
    assert erased == ERASED_TEXT


# --- Real commits ----------------------------------------------------------------------------


@pytest.fixture
async def committed_world(
    committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Party, SupportTicket]]:
    """A staff member and a visitor's ticket with real commits, and the audit writes recorded,
    not written (audit_log is append-only: a committed row could never be deleted). The rows
    are deleted afterwards."""

    async def recorded(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record_staff_action", recorded)
    async with committed.sessions() as session:
        staff_id = await make_staff(session, email=committed.email, role=UserRole.AGENT)
        ticket = SupportTicket(
            user_id=None,
            role=TicketRole.VISITOR,
            topic=TicketTopic.ACCOUNT,
            message=WRITER_MESSAGE,
            contact_name=VISITOR_NAME,
            contact_email=VISITOR_EMAIL,
        )
        session.add(ticket)
        await session.commit()
    try:
        yield Party(staff_id, headers_for(staff_id, UserRole.AGENT)), ticket
    finally:
        async with committed.sessions() as session:
            await session.execute(
                delete(SupportTicketReply).where(SupportTicketReply.staff_user_id == staff_id)
            )
            await session.execute(
                delete(SupportTicket).where(SupportTicket.contact_email == VISITOR_EMAIL)
            )
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id == staff_id))
            await session.execute(delete(User).where(User.id == staff_id))
            await session.commit()


async def test_the_email_goes_only_after_the_reply_is_committed(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    staff, ticket = committed_world
    seen: list[tuple[int, int]] = []

    async def reply_is_visible_elsewhere() -> None:
        # A second connection: it sees the reply only once it is committed.
        async with committed.sessions() as other:
            stored = await other.scalar(
                select(func.count())
                .select_from(SupportTicketReply)
                .where(SupportTicketReply.ticket_id == ticket.id)
            )
            moved = await other.scalar(
                select(func.count())
                .select_from(SupportTicket)
                .where(SupportTicket.id == ticket.id, SupportTicket.status == "in_progress")
            )
        seen.append((stored or 0, moved or 0))

    sender.on_send = reply_is_visible_elsewhere

    response = await committed.client.post(
        reply_path(ticket.id), json={"body": REPLY}, headers=staff.headers
    )

    assert response.status_code == 201, response.text
    assert seen == [(1, 1)]
    async with committed.sessions() as session:
        [stored] = await replies_of(session, ticket.id)
        assert stored.email_status is ReplyEmailStatus.SENT


async def test_retries_of_one_key_racing_each_other_send_one_email(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    staff, ticket = committed_world
    key = uuid.uuid4()
    headers = {**staff.headers, "Idempotency-Key": str(key)}

    responses = await asyncio.gather(
        *(
            committed.client.post(reply_path(ticket.id), json={"body": REPLY}, headers=headers)
            for _ in range(3)
        )
    )

    assert sorted(r.status_code for r in responses) == [200, 200, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert len(sender.sent) == 1
    async with committed.sessions() as session:
        assert len(await replies_of(session, ticket.id)) == 1


async def test_one_key_racing_on_two_tickets_writes_one_reply(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    """The unique index decides: the ticket's lock cannot, they are two tickets. The loser finds
    the winner's reply under its key, for another ticket: a 409, nothing sent."""
    staff, ticket = committed_world
    async with committed.sessions() as session:
        second = SupportTicket(
            user_id=None,
            role=TicketRole.VISITOR,
            topic=TicketTopic.ACCOUNT,
            message=WRITER_MESSAGE,
            contact_name=VISITOR_NAME,
            contact_email=VISITOR_EMAIL,
        )
        session.add(second)
        await session.commit()
    headers = {**staff.headers, "Idempotency-Key": str(uuid.uuid4())}

    responses = await asyncio.gather(
        *(
            committed.client.post(reply_path(ticket_id), json={"body": REPLY}, headers=headers)
            for ticket_id in (ticket.id, second.id)
        )
    )

    assert sorted(r.status_code for r in responses) == [201, 409]
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "idempotency_key_reused"
    }
    assert len(sender.sent) == 1
    async with committed.sessions() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(SupportTicketReply)
            .where(SupportTicketReply.staff_user_id == staff.id)
        )
    assert total == 1


async def committed_ticket(committed: Committed) -> SupportTicket:
    async with committed.sessions() as session:
        ticket = SupportTicket(
            user_id=None,
            role=TicketRole.VISITOR,
            topic=TicketTopic.ACCOUNT,
            message=WRITER_MESSAGE,
            contact_name=VISITOR_NAME,
            contact_email=VISITOR_EMAIL,
        )
        session.add(ticket)
        await session.commit()
    return ticket


async def failed_reply(
    committed: Committed, staff: Party, ticket: SupportTicket, sender: FakeSender
) -> uuid.UUID:
    """A stored reply whose email was refused (status failed, attempt 1); the sender is reset."""
    sender.error = EmailRefusedError()
    first = await committed.client.post(
        reply_path(ticket.id), json={"body": REPLY}, headers=staff.headers
    )
    assert (first.status_code, first.json()["email_status"]) == (201, "failed")
    sender.error = None
    return uuid.UUID(first.json()["id"])


async def test_a_resend_while_the_first_send_is_in_flight_sends_nothing(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    """#797 B1: the first send's claim (`sending`) is durable before its email goes, so a resend
    that finds the reply meanwhile is refused instead of sending the same reply a second time."""
    staff, ticket = committed_world
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def hold_the_first() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()

    sender.on_send = hold_the_first
    first = asyncio.create_task(
        committed.client.post(reply_path(ticket.id), json={"body": REPLY}, headers=staff.headers)
    )
    try:
        await asyncio.wait_for(entered.wait(), 10)
        async with committed.sessions() as session:
            [stored] = await replies_of(session, ticket.id)
            assert stored.email_status is ReplyEmailStatus.SENDING
            reply_id = stored.id
        second = await asyncio.wait_for(
            committed.client.post(
                f"{reply_path(ticket.id)}/{reply_id}/resend", headers=staff.headers
            ),
            10,
        )
    finally:
        release.set()
    original = await first

    assert (second.status_code, second.json()["error"]["code"]) == (409, "reply_sending")
    assert (original.status_code, original.json()["email_status"]) == (201, "sent")
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:1"]


async def test_two_resends_racing_send_once(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    staff, ticket = committed_world
    reply_id = await failed_reply(committed, staff, ticket, sender)
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        entered.set()
        await release.wait()

    sender.on_send = hold
    path = f"{reply_path(ticket.id)}/{reply_id}/resend"
    first = asyncio.create_task(committed.client.post(path, headers=staff.headers))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        second = await asyncio.wait_for(committed.client.post(path, headers=staff.headers), 10)
    finally:
        release.set()
    original = await first

    assert (second.status_code, second.json()["error"]["code"]) == (409, "reply_sending")
    assert (original.status_code, original.json()["email_status"]) == (200, "sent")
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:2"]


async def test_the_resend_claim_is_committed_before_its_email_goes(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    """#797 B3: at the moment of the second email, another connection already sees the reply
    `sending` and its attempt 2."""
    staff, ticket = committed_world
    reply_id = await failed_reply(committed, staff, ticket, sender)
    seen: list[tuple[ReplyEmailStatus, int]] = []

    async def durable_state() -> None:
        async with committed.sessions() as session:
            [stored] = await replies_of(session, ticket.id)
            seen.append((stored.email_status, stored.send_attempts))

    sender.on_send = durable_state
    answer = await committed.client.post(
        f"{reply_path(ticket.id)}/{reply_id}/resend", headers=staff.headers
    )

    assert (answer.status_code, answer.json()["email_status"]) == (200, "sent")
    assert seen == [(ReplyEmailStatus.SENDING, 2)]


async def test_a_resend_whose_audit_fails_sends_nothing_and_changes_nothing(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff, ticket = committed_world
    reply_id = await failed_reply(committed, staff, ticket, sender)
    sender.sent.clear()

    async def audit_fails(self: AuditService, *args: object, **kwargs: object) -> None:
        raise RuntimeError("an audit write that fails")

    monkeypatch.setattr(AuditService, "record_staff_action", audit_fails)
    answer = await committed.client.post(
        f"{reply_path(ticket.id)}/{reply_id}/resend", headers=staff.headers
    )

    assert answer.status_code == 500
    assert sender.sent == []
    async with committed.sessions() as session:
        [stored] = await replies_of(session, ticket.id)
        assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.FAILED, 1)


async def test_a_reply_whose_audit_fails_stores_and_sends_nothing(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff, ticket = committed_world

    async def audit_fails(self: AuditService, *args: object, **kwargs: object) -> None:
        raise RuntimeError("an audit write that fails")

    monkeypatch.setattr(AuditService, "record_staff_action", audit_fails)
    answer = await committed.client.post(
        reply_path(ticket.id), json={"body": REPLY}, headers=staff.headers
    )

    assert answer.status_code == 500
    assert sender.sent == []
    async with committed.sessions() as session:
        assert await replies_of(session, ticket.id) == []


async def test_the_staff_limit_is_exact_across_tickets_under_concurrency(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#797 B2: PER_DAY - 1 replies exist; three sends to three tickets at once. Each pauses
    right after it counted, long enough for the others to count too: without the staff lock all
    three see one free slot and all insert."""
    staff, first = committed_world
    tickets = [first, await committed_ticket(committed), await committed_ticket(committed)]
    earlier = await committed_ticket(committed)  # the day's earlier replies, off the three
    async with committed.sessions() as session:
        session.add_all(
            SupportTicketReply(
                ticket_id=earlier.id,
                staff_user_id=staff.id,
                body=REPLY,
                email_status=ReplyEmailStatus.SENT,
            )
            for _ in range(PER_DAY - 1)
        )
        await session.commit()
    counted = SupportReplyRepository.count_by_staff_since

    first_counted, release = asyncio.Event(), asyncio.Event()
    counts = 0

    async def first_count_waits(self: SupportReplyRepository, *args: Any) -> int:
        nonlocal counts
        result = await counted(self, *args)
        counts += 1
        if counts == 1:  # the one that holds the staff lock: it waits for the others to queue
            first_counted.set()
            await release.wait()
        return result

    monkeypatch.setattr(SupportReplyRepository, "count_by_staff_since", first_count_waits)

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
                reply_path(ticket.id), json={"body": REPLY}, headers=staff.headers
            )
        )
        for ticket in tickets
    ]
    try:
        await asyncio.wait_for(first_counted.wait(), 10)
        # Deterministic: the other two are queued on the staff lock (without it they would not
        # wait: they would count too, and this never reaches two) before the first goes on.
        async with asyncio.timeout(10):
            # ASYNC110: the database's lock table is polled; it has no event to wait on.
            while await waiting_for_the_lock() < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    finally:
        release.set()
    answers = await asyncio.gather(*requests)

    assert sorted(r.status_code for r in answers) == [201, 429, 429]
    assert {r.json()["error"]["code"] for r in answers if r.status_code == 429} == {
        "staff_reply_limit"
    }
    assert len(sender.sent) == 1
    async with committed.sessions() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(SupportTicketReply)
            .where(SupportTicketReply.staff_user_id == staff.id)
        )
    assert total == PER_DAY


# ---- Round 2 (#797 B4, B5): an outcome that is not known is never turned into a new send ----


async def age_attempt(
    session: AsyncSession,
    reply_id: uuid.UUID,
    *,
    since_submitted: timedelta,
    since_claim: timedelta,
) -> None:
    """Moves the attempt's first submission and its last claim into the past."""
    await session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.id == reply_id)
        .values(
            attempt_submitted_at=func.now() - since_submitted,
            updated_at=func.now() - since_claim,
        )
    )


def provider_that_loses_the_first_answer(app: FastAPI, then: Any) -> list[str]:
    """The real adapter on a mock transport: the first call times out (the answer is lost), every
    later one is `then(request)`. Returns the provider keys it was asked with, in order."""
    keys: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["Idempotency-Key"])
        if len(keys) == 1:
            raise httpx.ReadTimeout("the answer was lost", request=request)
        result: httpx.Response = then(request)
        return result

    adapter = ResendEmailSender(
        api_key="fixture",
        sender="support@example.com",
        timeout_seconds=1,
        transport=httpx.MockTransport(respond),
    )
    app.dependency_overrides[get_email_sender] = lambda: adapter
    return keys


@pytest.mark.parametrize("name", ["concurrent_idempotent_requests", "invalid_idempotent_request"])
async def test_a_provider_idempotency_conflict_is_not_a_refusal_and_unlocks_nothing(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    name: str,
) -> None:
    """B4: after a lost answer, a retry that gets a 409 idempotency answer learns nothing about
    the first submission. The reply stays `sending` under the same attempt; no new key."""
    keys = provider_that_loses_the_first_answer(
        app, lambda request: httpx.Response(409, json={"name": name, "message": "x"})
    )
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    first = await reply(db_client, world.agent, ticket_id)
    assert (first.status_code, first.json()["email_status"]) == (201, "sending")
    reply_id = uuid.UUID(first.json()["id"])
    await age_attempt(
        db_session, reply_id, since_submitted=timedelta(hours=1), since_claim=timedelta(hours=1)
    )
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"

    second = await db_client.post(path, headers=world.agent.headers)
    third = await db_client.post(path, headers=world.agent.headers)

    assert (second.status_code, second.json()["email_status"]) == (200, "sending")
    assert (third.status_code, third.json()["error"]["code"]) == (409, "reply_sending")
    assert [key.rsplit(":", 1)[1] for key in keys] == ["1", "1"]  # never a second attempt
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.SENDING, 1)


async def test_a_refusal_of_a_retry_does_not_prove_the_first_submission_was_refused(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
) -> None:
    """Even a clean, documented 4xx on the retry (here a 400 validation_error) says nothing
    about the lost first submission: still `sending`, same attempt, not `failed`."""
    keys = provider_that_loses_the_first_answer(
        app, lambda request: httpx.Response(400, json={"name": "validation_error", "message": "x"})
    )
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    first = await reply(db_client, world.agent, ticket_id)
    reply_id = uuid.UUID(first.json()["id"])
    await age_attempt(
        db_session, reply_id, since_submitted=timedelta(hours=1), since_claim=timedelta(hours=1)
    )

    retry = await db_client.post(
        f"{reply_path(ticket_id)}/{reply_id}/resend", headers=world.agent.headers
    )

    assert (retry.status_code, retry.json()["email_status"]) == (200, "sending")
    assert [key.rsplit(":", 1)[1] for key in keys] == ["1", "1"]


async def test_a_first_submission_that_is_refused_for_certain_is_failed(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
) -> None:
    """The contrast: a documented 4xx on the FIRST submission of an attempt proves nothing was
    accepted, so a resend may start a new attempt (a new key) at once."""
    keys: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["Idempotency-Key"])
        if len(keys) == 1:
            return httpx.Response(400, json={"name": "validation_error", "message": "x"})
        return httpx.Response(200, json={"id": "provider-id"})

    adapter = ResendEmailSender(
        api_key="fixture",
        sender="support@example.com",
        timeout_seconds=1,
        transport=httpx.MockTransport(respond),
    )
    app.dependency_overrides[get_email_sender] = lambda: adapter
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id

    first = await reply(db_client, world.agent, ticket_id)
    assert (first.status_code, first.json()["email_status"]) == (201, "failed")
    again = await db_client.post(
        f"{reply_path(ticket_id)}/{first.json()['id']}/resend", headers=world.agent.headers
    )

    assert (again.status_code, again.json()["email_status"]) == (200, "sent")
    assert [key.rsplit(":", 1)[1] for key in keys] == ["1", "2"]


async def unknown_reply(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A reply whose first email had an unknown outcome (a lost answer): (ticket id, reply id)."""
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailUnavailableError()
    first = await reply(db_client, world.agent, ticket_id)
    assert (first.status_code, first.json()["email_status"]) == (201, "sending")
    sender.error = None
    return ticket_id, uuid.UUID(first.json()["id"])


async def test_a_retry_inside_the_providers_window_reuses_the_key(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """B5, two margins before the window's end: the provider still keeps the key."""
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    await age_attempt(
        db_session,
        reply_id,
        since_submitted=WINDOW - 2 * MARGIN,
        since_claim=WINDOW - 2 * MARGIN,
    )

    retry = await db_client.post(
        f"{reply_path(ticket_id)}/{reply_id}/resend", headers=world.agent.headers
    )

    assert (retry.status_code, retry.json()["email_status"]) == (200, "sent")
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:1"]


async def test_past_the_providers_window_the_reply_is_unconfirmed_and_nothing_is_sent(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """B5, a margin past the window: a same-key retry could send a second copy, so
    nothing is sent; the reply becomes `unconfirmed` (terminal), whatever the claim's age."""
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    await age_attempt(
        db_session,
        reply_id,
        since_submitted=WINDOW + MARGIN,
        since_claim=WINDOW + MARGIN,
    )
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"

    seen_before = await db_client.get(f"{STAFF}/{ticket_id}", headers=world.agent.headers)
    retry = await db_client.post(path, headers=world.agent.headers)
    again = await db_client.post(path, headers=world.agent.headers)
    flag_off = await db_client.post(
        path, json={"confirm_may_duplicate": False}, headers=world.agent.headers
    )

    # Shown as unconfirmed even before anyone tries (derived), then stored as such.
    assert [r["email_status"] for r in seen_before.json()["replies"]] == ["unconfirmed"]
    for answer in (retry, again, flag_off):
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "reply_unconfirmed")
    assert sender.sent == []
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.UNCONFIRMED, 1)


async def test_an_unconfirmed_reply_is_sent_only_on_an_explicit_confirmed_new_attempt(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    await age_attempt(
        db_session, reply_id, since_submitted=timedelta(hours=25), since_claim=timedelta(hours=25)
    )
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"
    assert (await db_client.post(path, headers=world.agent.headers)).status_code == 409

    confirmed = await db_client.post(
        path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )

    assert (confirmed.status_code, confirmed.json()["email_status"]) == (200, "sent")
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:2"]
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.SENT, 2)
    resend_rows = [
        row
        for row in await audit_of(db_session, ticket_id)
        if row.action == "support_ticket.reply_resend"
    ]
    assert [row.after["confirmed_may_duplicate"] for row in resend_rows] == [True]
    assert resend_rows[0].before == {"email_status": "unconfirmed"}


async def test_the_confirm_flag_sends_nothing_that_is_not_unconfirmed(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The flag is no bypass: a recent `sending` and a `sent` reply stay refused with it."""
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"
    recent = await db_client.post(
        path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )
    sent = await reply(db_client, world.agent, ticket_id, key=uuid.uuid4())
    sent_path = f"{reply_path(ticket_id)}/{sent.json()['id']}/resend"
    after_sent = await db_client.post(
        sent_path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )
    junk = await db_client.post(path, json={"other": 1}, headers=world.agent.headers)

    assert (recent.status_code, recent.json()["error"]["code"]) == (409, "reply_sending")
    assert (after_sent.status_code, after_sent.json()["error"]["code"]) == (
        409,
        "reply_already_sent",
    )
    assert junk.status_code == 422
    assert [message.key for message in sender.sent] == [
        f"support-ticket-reply:{sent.json()['id']}:1"
    ]


async def test_repeated_uncertain_retries_do_not_extend_the_providers_window(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """Each retry refreshes the claim time (the wait before the next one), never the attempt's
    first submission, which is what the window counts from."""
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    await age_attempt(
        db_session,
        reply_id,
        since_submitted=WINDOW - 2 * MARGIN,
        since_claim=timedelta(hours=1),
    )
    [before] = await replies_of(db_session, ticket_id)
    submitted, claimed = before.attempt_submitted_at, before.updated_at
    sender.error = EmailUnavailableError()  # the retry is lost too

    retry = await db_client.post(
        f"{reply_path(ticket_id)}/{reply_id}/resend", headers=world.agent.headers
    )

    assert (retry.status_code, retry.json()["email_status"]) == (200, "sending")
    [after] = await replies_of(db_session, ticket_id)
    assert after.attempt_submitted_at == submitted
    assert after.updated_at > claimed


# ---- Round 3 (#797 B6): a late answer never overwrites a newer claim of the same attempt ----


@dataclass(frozen=True)
class LateFirstAnswer:
    """What the first send's provider answer was, what the retry's was, and where it all ends."""

    first: str  # refused (a documented 429) | accepted (200)
    retry: str  # accepted | refused | lost (a timeout)
    final: ReplyEmailStatus


LATE_FIRST_ANSWERS = [
    # The Gatekeeper's probe: the first refusal lands after the retry was claimed and accepted.
    LateFirstAnswer("refused", "accepted", ReplyEmailStatus.SENT),
    LateFirstAnswer("refused", "lost", ReplyEmailStatus.SENDING),
    LateFirstAnswer("refused", "refused", ReplyEmailStatus.SENDING),
    LateFirstAnswer("accepted", "accepted", ReplyEmailStatus.SENT),
    LateFirstAnswer("accepted", "lost", ReplyEmailStatus.SENDING),
    LateFirstAnswer("accepted", "refused", ReplyEmailStatus.SENDING),
]


@pytest.mark.parametrize("case", LATE_FIRST_ANSWERS, ids=lambda c: f"{c.first}-then-{c.retry}")
async def test_a_late_first_answer_never_overwrites_the_claim_of_a_same_attempt_retry(
    app: FastAPI,
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    monkeypatch: pytest.MonkeyPatch,
    case: LateFirstAnswer,
) -> None:
    """The first send's answer is known but its recording is delayed; meanwhile the aged claim is
    retried (the same attempt, the same key). Whatever the late answer says, it belongs to a claim
    that is no longer the current one: it is dropped, the retry's claim is untouched, no other
    resend gets a new key, and the provider never accepts two keys (one email at most)."""
    staff, ticket = committed_world
    first_recorded_late = asyncio.Event()
    release_first = asyncio.Event()
    retry_in_flight = asyncio.Event()
    release_retry = asyncio.Event()
    keys: list[str] = []
    accepted: set[str] = set()
    original_finish = SupportReplyRepository.finish_attempt

    async def hold_the_first_claims_answer(
        self: SupportReplyRepository, reply_id: uuid.UUID, claim: Claim, outcome: ReplyEmailStatus
    ) -> bool:
        if claim.seq == 1:
            first_recorded_late.set()
            await release_first.wait()
        return await original_finish(self, reply_id, claim, outcome)

    async def provider(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["Idempotency-Key"])
        call = len(keys)
        answer = {1: case.first, 2: case.retry}.get(call, "accepted")
        if call == 2:
            retry_in_flight.set()
            await release_retry.wait()
        if answer == "lost":
            raise httpx.ReadTimeout("the answer never came")
        if answer == "refused":
            return httpx.Response(429, json={"name": "rate_limit_exceeded"})
        accepted.add(request.headers["Idempotency-Key"])
        return httpx.Response(200, json={"id": "local-test-provider-id"})

    monkeypatch.setattr(SupportReplyRepository, "finish_attempt", hold_the_first_claims_answer)
    app.dependency_overrides[get_email_sender] = lambda: ResendEmailSender(
        api_key="fixture",
        sender="support@example.invalid",
        timeout_seconds=5,
        transport=httpx.MockTransport(provider),
    )

    async def status_of(reply_id: uuid.UUID) -> ReplyEmailStatus:
        async with committed.sessions() as session:
            row = await session.get(SupportTicketReply, reply_id, populate_existing=True)
            assert row is not None
            return row.email_status

    initial = asyncio.create_task(reply(committed.client, staff, ticket.id))
    retry: asyncio.Task[httpx.Response] | None = None
    try:
        await asyncio.wait_for(first_recorded_late.wait(), 10)
        async with committed.sessions() as session:
            [row] = await replies_of(session, ticket.id)
            reply_id = row.id
            await age_attempt(
                session,
                reply_id,
                since_submitted=timedelta(hours=1),
                since_claim=timedelta(minutes=10),
            )
            await session.commit()
        path = f"{reply_path(ticket.id)}/{reply_id}/resend"
        retry = asyncio.create_task(committed.client.post(path, headers=staff.headers))
        await asyncio.wait_for(retry_in_flight.wait(), 10)

        release_first.set()  # the first send's answer is recorded NOW: after the retry's claim
        first_answer = await asyncio.wait_for(initial, 10)
        assert first_answer.status_code == 201
        # Its answer was dropped: the retry's claim is what the row shows, and it is fresh, so
        # another resend is refused instead of getting a new key.
        assert await status_of(reply_id) is ReplyEmailStatus.SENDING
        another = await asyncio.wait_for(committed.client.post(path, headers=staff.headers), 10)
        assert (another.status_code, another.json()["error"]["code"]) == (409, "reply_sending")

        release_retry.set()
        retried = await asyncio.wait_for(retry, 10)
        assert retried.status_code == 200
    finally:
        release_first.set()
        release_retry.set()
        await asyncio.gather(initial, *([retry] if retry is not None else []))

    assert await status_of(reply_id) is case.final
    if case.final is ReplyEmailStatus.SENDING:
        # Still not known: once aged, the next resend is the same attempt under the same key.
        async with committed.sessions() as session:
            await age_attempt(
                session,
                reply_id,
                since_submitted=timedelta(hours=1),
                since_claim=timedelta(minutes=10),
            )
            await session.commit()
        again = await committed.client.post(path, headers=staff.headers)
        assert (again.status_code, again.json()["email_status"]) == (200, "sent")
    assert set(keys) == {f"support-ticket-reply:{reply_id}:1"}  # never a second key
    assert len(accepted) <= 1


async def test_the_dedup_window_is_capped_at_the_providers_retention() -> None:
    """Resend keeps an idempotency key 24 hours: a longer window would let a same-key retry send
    again after the provider forgot the key."""
    # The operational default sits an hour below the provider's 24 hours; 24 hours is the hard cap.
    assert make_settings().support_reply_dedup_window_seconds == 82_800
    assert make_settings(support_reply_dedup_window_seconds=86_400)
    assert (
        make_settings(support_reply_dedup_window_seconds=1).support_reply_dedup_window_seconds == 1
    )
    for too_long in (86_401, 172_800):
        with pytest.raises(ValidationError, match="support_reply_dedup_window_seconds"):
            make_settings(support_reply_dedup_window_seconds=too_long)


# ---- Round 5 (#797 B7): a same-key retry must be RECEIVED while the provider knows the key ----

PROVIDER_RETENTION: Final = timedelta(hours=24)
HTTP_PHASES: Final = 4  # the adapter's budget is this many per-phase timeouts


@dataclass(frozen=True)
class DeadlineCase:
    """A same-key retry decided with `left` seconds of the window left, dispatched `delay` seconds
    later, through an adapter whose per-phase timeout is `timeout`. `sent`: whether the provider is
    to be called at all; `claimed`: whether the retry's claim was made before it was dropped."""

    timeout: float
    left: float
    delay: float
    sent: bool
    claimed: bool = True

    @property
    def id(self) -> str:
        return f"timeout{self.timeout:g}-left{self.left:g}-delay{self.delay:g}"


def deadline_cases() -> list[DeadlineCase]:
    margin = float(MARGIN.total_seconds())
    cases: list[DeadlineCase] = []
    for timeout in (1.0, 5.0):
        need = HTTP_PHASES * timeout + margin  # one send's whole budget plus the margin
        cases += [
            DeadlineCase(timeout, need + 1, 0, sent=True),
            DeadlineCase(timeout, need, 0, sent=True),  # the boundary is inclusive
            DeadlineCase(timeout, need - 1, 0, sent=False, claimed=False),  # decided too late
            DeadlineCase(timeout, need + 2, 1, sent=True),
            DeadlineCase(timeout, need + 2, 2, sent=True),  # exactly `need` left at the call
            DeadlineCase(timeout, need + 2, 3, sent=False),  # one second short at the call
            DeadlineCase(timeout, need + 1, 2, sent=False),  # the Gatekeeper's shape
            DeadlineCase(timeout, need + 1, need + 6, sent=False),  # crosses the deadline itself
            DeadlineCase(timeout, 3600, 2, sent=True),  # far inside: the control
            DeadlineCase(timeout, -3600, 0, sent=False, claimed=False),  # long expired: control
        ]
    return cases


class FrozenDatabaseClock:
    """Stands in for `func` in the support repository: `now()` is a literal the test moves, every
    other function is SQLAlchemy's. No sleeping, and the same clock for every statement."""

    def __init__(self, at: list[datetime | None]) -> None:
        self._at = at

    def __getattr__(self, name: str) -> Any:
        return getattr(func, name)

    def now(self) -> Any:
        moment = self._at[0]
        return func.now() if moment is None else literal(moment)


@pytest.mark.parametrize("case", deadline_cases(), ids=lambda c: c.id)
async def test_a_same_key_retry_is_dispatched_only_with_the_send_budget_and_margin_left(
    app: FastAPI,
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    monkeypatch: pytest.MonkeyPatch,
    case: DeadlineCase,
) -> None:
    """Frozen clock, real commits, the real adapter on a local transport. The window is the
    provider's own 24 hours here, so the provider's expiry IS the window's end and a retry that
    arrives late is a second delivery. The eligibility of the retry is asked again, fresh, right
    before the provider call: a decision that was valid `delay` seconds ago does not count."""
    staff, ticket = committed_world
    app.dependency_overrides[get_app_settings] = lambda: app.state.settings.model_copy(
        update={"support_reply_dedup_window_seconds": int(PROVIDER_RETENTION.total_seconds())}
    )
    clock: list[datetime | None] = [None]
    budget = timedelta(seconds=HTTP_PHASES * case.timeout)
    provider_expiry: dict[str, datetime] = {}
    calls: list[str] = []
    deliveries: list[str] = []
    original_deliver = SupportReplyService._deliver

    async def provider(request: httpx.Request) -> httpx.Response:
        key = request.headers["Idempotency-Key"]
        calls.append(key)
        if len(calls) == 1:
            async with committed.sessions() as session:
                [row] = await replies_of(session, ticket.id)
                clock[0] = row.attempt_submitted_at + timedelta(milliseconds=100)
        assert clock[0] is not None
        # The worst case: the retry is received a whole budget after it was dispatched.
        received = clock[0] + (budget if len(calls) > 1 else timedelta(0))
        if key not in provider_expiry or received >= provider_expiry[key]:
            provider_expiry[key] = received + PROVIDER_RETENTION
            deliveries.append(key)
        if len(calls) == 1:
            raise httpx.ReadTimeout("the provider accepted it and the answer was lost")
        return httpx.Response(200, json={"id": "local-provider-id"})

    async def delayed_dispatch(self: SupportReplyService, *args: Any, **kwargs: Any) -> Any:
        if calls and clock[0] is not None:
            clock[0] += timedelta(seconds=case.delay)  # time passes between decision and call
        return await original_deliver(self, *args, **kwargs)

    monkeypatch.setattr(repository_module, "func", FrozenDatabaseClock(clock))
    monkeypatch.setattr(SupportReplyService, "_deliver", delayed_dispatch)
    app.dependency_overrides[get_email_sender] = lambda: ResendEmailSender(
        api_key="fixture",
        sender="support@example.invalid",
        timeout_seconds=case.timeout,
        transport=httpx.MockTransport(provider),
    )

    first = await reply(committed.client, staff, ticket.id)
    assert (first.status_code, first.json()["email_status"]) == (201, "sending")
    reply_id = uuid.UUID(first.json()["id"])
    async with committed.sessions() as session:
        row = await session.get(SupportTicketReply, reply_id, populate_existing=True)
        assert row is not None
        submitted = row.attempt_submitted_at
    clock[0] = submitted + PROVIDER_RETENTION - timedelta(seconds=case.left)

    answer = await committed.client.post(
        f"{reply_path(ticket.id)}/{reply_id}/resend", headers=staff.headers
    )

    async with committed.sessions() as session:
        stored = await session.get(SupportTicketReply, reply_id, populate_existing=True)
        assert stored is not None
        outcome = (stored.email_status, stored.send_attempts, stored.claim_seq)
    assert len(deliveries) == 1, f"a second delivery under one key: calls={len(calls)}"
    if case.sent:
        assert (answer.status_code, answer.json()["email_status"]) == (200, "sent")
        assert len(calls) == 2
        assert set(calls) == {f"support-ticket-reply:{reply_id}:1"}
        assert outcome == (ReplyEmailStatus.SENT, 1, 2)
    else:
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "reply_unconfirmed")
        assert len(calls) == 1  # the provider was never asked again
        assert outcome == (ReplyEmailStatus.UNCONFIRMED, 1, 2 if case.claimed else 1)


def test_the_dispatch_margin_is_a_positive_setting_with_a_default_of_a_minute() -> None:
    assert make_settings().support_reply_dispatch_margin_seconds == 60
    assert (
        make_settings(support_reply_dispatch_margin_seconds=5).support_reply_dispatch_margin_seconds
        == 5
    )
    for bad in (0, -1):
        with pytest.raises(ValidationError, match="support_reply_dispatch_margin_seconds"):
            make_settings(support_reply_dispatch_margin_seconds=bad)
