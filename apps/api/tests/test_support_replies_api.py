"""Staff answer a support ticket by email (#775): POST /v1/admin/support/tickets/{id}/replies and
its resend, the replies in the ticket's detail, the reply count in the list. The email is a fake
sender; the committed-session tests prove the order (reply committed, then email) and the
retries."""

import asyncio
import logging
import random
import uuid
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final

import httpx
import pytest
from fastapi import Depends, FastAPI
from pydantic import ValidationError
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.integrations.email import (
    EmailRefusedError,
    EmailUnavailableError,
    ResendEmailSender,
    get_email_sender,
)
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction
from app.modules.auth.models import RefreshToken
from app.modules.support.erasure import erase_messages
from app.modules.support.models import (
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketReply,
    TicketRole,
    TicketStatus,
    TicketTopic,
)
from app.modules.support.replies import ReplyConfig, SupportReplyService
from app.modules.support.repository import (
    EMAIL_ATTEMPT_ACTIONS,
    Claim,
    SupportReplyRepository,
)
from app.modules.support.router import get_support_reply_service
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT, UserRole
from app.observability import JsonFormatter
from tests.audit_helpers import make_staff
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, Committed, make_settings
from tests.job_world import JobWorld, Party, build_world, headers_for
from tests.staff_helpers import revoke_all
from tests.test_support_public_tickets_api import body as public_body
from tests.test_support_public_tickets_api import visitor

STAFF: Final = "/v1/admin/support/tickets"
PUBLIC: Final = "/v1/support/public-tickets"
# Not the defaults (20, 10 and 3), so the tests prove the values come from settings.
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


async def test_a_lost_answer_leaves_the_reply_sending_then_unconfirmed_and_is_never_sent_again(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    """The provider may have accepted a message whose answer was lost: that is not `failed`. The
    api never sends it again by itself: a resend is refused (409 `reply_sending`) until the claim
    is older than the timeout, then the reply counts as `unconfirmed` and only an explicit
    confirmation sends it, as a NEW attempt under a new key."""
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailUnavailableError()  # not a 4xx: no certainty either way

    first = await reply(db_client, world.agent, ticket_id)

    assert (first.status_code, first.json()["email_status"]) == (201, "sending")
    reply_id = uuid.UUID(first.json()["id"])
    resend_path = f"{reply_path(ticket_id)}/{reply_id}/resend"
    sender.error = None
    too_soon = await db_client.post(resend_path, headers=world.agent.headers)
    assert (too_soon.status_code, too_soon.json()["error"]["code"]) == (409, "reply_sending")
    assert sender.sent == []

    await age_claim(db_session, reply_id, timedelta(hours=1))
    shown = await db_client.get(f"{STAFF}/{ticket_id}", headers=world.agent.headers)
    assert [item["email_status"] for item in shown.json()["replies"]] == ["unconfirmed"]
    later = await db_client.post(resend_path, headers=world.agent.headers)
    assert (later.status_code, later.json()["error"]["code"]) == (409, "reply_unconfirmed")
    assert sender.sent == []  # never sent again by itself

    confirmed = await db_client.post(
        resend_path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )

    assert (confirmed.status_code, confirmed.json()["email_status"]) == (200, "sent")
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:2"]
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.SENT, 2)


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
    retry = await repository.claim_attempt(reply_id, first)
    assert retry == Claim(attempt=2, seq=2)  # every claim is a NEW attempt

    async def status() -> ReplyEmailStatus:
        return (await replies_of(db_session, ticket.id))[0].email_status

    # The first send's answers, late, whatever they say: dropped.
    assert not await repository.finish_attempt(reply_id, first, ReplyEmailStatus.FAILED)
    assert not await repository.finish_attempt(reply_id, first, ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.SENDING
    # A claim that never existed: dropped.
    assert not await repository.finish_attempt(reply_id, Claim(1, 9), ReplyEmailStatus.SENT)
    assert not await repository.finish_attempt(reply_id, Claim(3, 2), ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.SENDING
    # A claim decided on a stale read does not take effect either.
    assert await repository.claim_attempt(reply_id, first) is None
    assert not await repository.mark_unconfirmed(reply_id, first)
    assert await status() is ReplyEmailStatus.SENDING
    # The current claim's answer is recorded, once.
    assert await repository.finish_attempt(reply_id, retry, ReplyEmailStatus.FAILED)
    assert await status() is ReplyEmailStatus.FAILED
    assert not await repository.finish_attempt(reply_id, retry, ReplyEmailStatus.SENT)
    assert await status() is ReplyEmailStatus.FAILED  # `sent` never overwrites a `failed`

    # A new attempt is a new claim again; the answer of attempt 1 never touches it.
    second = await repository.claim_attempt(reply_id, retry)
    assert second == Claim(attempt=3, seq=3)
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
            await revoke_all(session, staff_id)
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
    """#797 B2: PER_DAY - 1 emails were sent today; three sends to three tickets at once. Each
    pauses right after it counted, long enough for the others to count too: without the staff
    lock all three see one free slot and all insert.

    The count is of audit rows (#829), and the audit log is append-only: a committed row could
    never be deleted, so the audit writes are stood in for by a count (committed_world records
    none)."""
    staff, first = committed_world
    tickets = [first, await committed_ticket(committed), await committed_ticket(committed)]
    recorded = PER_DAY - 1  # the day's earlier emails, and then each audit write of a send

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
        result = recorded
        counts += 1
        if counts == 1:  # the one that holds the staff lock: it waits for the others to queue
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
    assert recorded == PER_DAY
    async with committed.sessions() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(SupportTicketReply)
            .where(SupportTicketReply.staff_user_id == staff.id)
        )
    assert total == 1


# ---- #797 round 6: no automatic same-key retry exists; an unknown outcome is dispatched once ----


async def age_claim(session: AsyncSession, reply_id: uuid.UUID, by: timedelta) -> None:
    """Moves the reply's current claim `by` into the past, by the database's own clock."""
    await session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.id == reply_id)
        .values(claimed_at=func.clock_timestamp() - by)
    )


class ProcessClock:
    """The process's monotonic clock, as the test moves it. With `slow_start`, the first read (the
    request's start) is 0 and every later one is that many seconds on: a dispatch that was held
    up that long between the request's start and the provider call."""

    def __init__(self, slow_start: float | None = None) -> None:
        self.now = 1_000.0
        self._slow = slow_start
        self._reads = 0

    def __call__(self) -> float:
        self._reads += 1
        if self._slow is None:
            return self.now
        return self.now if self._reads == 1 else self.now + self._slow


def use_process_clock(app: FastAPI, clock: ProcessClock) -> None:
    """Builds the reply service with `clock` as its monotonic clock."""

    def build(
        session: Annotated[AsyncSession, Depends(get_session)],
        config: Annotated[Settings, Depends(get_app_settings)],
    ) -> SupportReplyService:
        return SupportReplyService(session, ReplyConfig.from_settings(config), monotonic=clock)

    app.dependency_overrides[get_support_reply_service] = build


START_LIMIT: Final = make_settings().support_reply_dispatch_start_limit_seconds


@pytest.mark.parametrize("name", ["concurrent_idempotent_requests", "invalid_idempotent_request"])
async def test_a_provider_idempotency_conflict_is_not_a_refusal_and_is_never_asked_again(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    name: str,
) -> None:
    """A 409 idempotency answer learns nothing about whether the message went out: the reply stays
    `sending`, the provider is asked ONCE, and no timer, resend or age makes the api ask it again
    under that key: after the timeout it is `unconfirmed`."""
    keys: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["Idempotency-Key"])
        return httpx.Response(409, json={"name": name, "message": "x"})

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
    assert (first.status_code, first.json()["email_status"]) == (201, "sending")
    reply_id = uuid.UUID(first.json()["id"])
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"

    young = await db_client.post(path, headers=world.agent.headers)
    await age_claim(db_session, reply_id, timedelta(days=2))
    old = await db_client.post(path, headers=world.agent.headers)

    assert (young.status_code, young.json()["error"]["code"]) == (409, "reply_sending")
    assert (old.status_code, old.json()["error"]["code"]) == (409, "reply_unconfirmed")
    assert [key.rsplit(":", 1)[1] for key in keys] == ["1"]  # asked once, ever
    [stored] = await replies_of(db_session, ticket_id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.UNCONFIRMED, 1)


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


async def test_an_unconfirmed_reply_is_sent_only_on_an_explicit_confirmed_new_attempt(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket_id, reply_id = await unknown_reply(db_client, db_session, world, sender)
    await age_claim(db_session, reply_id, timedelta(hours=1))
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


@pytest.mark.parametrize(
    ("slow_by", "dispatched"),
    [
        (0.0, True),
        (START_LIMIT - 1, True),
        (START_LIMIT, True),  # the limit itself is still in time
        (START_LIMIT + 0.001, False),
        (START_LIMIT + 3_600, False),
        (-3_600.0, True),  # a clock that went back only shortens the wait: never a late send
    ],
)
async def test_a_dispatch_starts_only_within_the_start_limit_of_its_request(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    slow_by: float,
    dispatched: bool,
) -> None:
    """The check is on the process's monotonic clock, from before the request's first statement
    to the line before the provider call. A dispatch that could not start in time sends nothing:
    the reply stays `sending` (then `unconfirmed`) and only a confirmation sends it, once."""
    use_process_clock(app, ProcessClock(slow_start=slow_by))
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id

    answer = await reply(db_client, world.agent, ticket_id)

    reply_id = answer.json()["id"]
    assert answer.status_code == 201
    if dispatched:
        assert answer.json()["email_status"] == "sent"
        assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:1"]
        return
    assert answer.json()["email_status"] == "sending"
    assert sender.sent == []  # nothing left the process
    use_process_clock(app, ProcessClock())
    await age_claim(db_session, uuid.UUID(reply_id), timedelta(hours=1))
    path = f"{reply_path(ticket_id)}/{reply_id}/resend"
    assert (await db_client.post(path, headers=world.agent.headers)).status_code == 409
    assert sender.sent == []
    confirmed = await db_client.post(
        path, json={"confirm_may_duplicate": True}, headers=world.agent.headers
    )
    assert (confirmed.status_code, confirmed.json()["email_status"]) == (200, "sent")
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:2"]


@pytest.mark.parametrize(("slow_by", "dispatched"), [(0.0, True), (START_LIMIT + 1, False)])
async def test_a_resend_whose_dispatch_cannot_start_in_time_sends_nothing(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    slow_by: float,
    dispatched: bool,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()
    failed = await reply(db_client, world.agent, ticket_id)
    reply_id = failed.json()["id"]
    sender.error = None
    use_process_clock(app, ProcessClock(slow_start=slow_by))

    again = await db_client.post(
        f"{reply_path(ticket_id)}/{reply_id}/resend", headers=world.agent.headers
    )

    assert again.status_code == 200
    assert again.json()["email_status"] == ("sent" if dispatched else "sending")
    assert [message.key for message in sender.sent] == (
        [f"support-ticket-reply:{reply_id}:2"] if dispatched else []
    )


@pytest.mark.parametrize(("delay", "dispatched"), [(1.0, True), (START_LIMIT + 1, False)])
async def test_a_database_step_that_answers_late_cannot_authorize_a_dispatch(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    delay: float,
    dispatched: bool,
) -> None:
    """B7: an earlier statement (here the audit write) is answered `delay` seconds late. Whatever
    the database's clock said before it, the decision is taken at the line before the provider
    call, on the process's own clock: it sees the delay."""
    clock = ProcessClock()
    use_process_clock(app, clock)
    original = AuditService.record_staff_action

    async def late(self: AuditService, *args: Any, **kwargs: Any) -> Any:
        clock.now += delay
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AuditService, "record_staff_action", late)
    ticket = await visitor_ticket(db_session)

    answer = await reply(db_client, world.agent, ticket.id)

    assert (answer.status_code, answer.json()["email_status"]) == (
        201,
        "sent" if dispatched else "sending",
    )
    assert len(sender.sent) == (1 if dispatched else 0)


async def test_a_held_dispatch_is_never_sent_after_a_newer_attempt_exists(
    app: FastAPI,
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B8: attempt 2's dispatch is held after its claim commit; it ages past the timeout; a staff
    member confirms and attempt 3 is sent; the held one is released. The provider must see key 3
    only: the held dispatch is past its start limit, so it sends nothing."""
    staff, ticket = committed_world
    reply_id = await failed_reply(committed, staff, ticket, sender)
    clock = ProcessClock()
    use_process_clock(app, clock)
    entered, release = asyncio.Event(), asyncio.Event()
    original = SupportReplyService._deliver
    held = False

    async def hold_the_first_dispatch(self: SupportReplyService, *args: Any, **kwargs: Any) -> Any:
        nonlocal held
        if not held:
            held = True
            entered.set()
            await release.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SupportReplyService, "_deliver", hold_the_first_dispatch)
    path = f"{reply_path(ticket.id)}/{reply_id}/resend"
    first = asyncio.create_task(committed.client.post(path, headers=staff.headers))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        clock.now += START_LIMIT + 1  # the held dispatch is now too old to start
        async with committed.sessions() as session:
            await session.execute(
                update(SupportTicketReply)
                .where(SupportTicketReply.id == reply_id)
                .values(claimed_at=func.clock_timestamp() - timedelta(hours=1))
            )
            await session.commit()
        confirmed = await asyncio.wait_for(
            committed.client.post(
                path, json={"confirm_may_duplicate": True}, headers=staff.headers
            ),
            10,
        )
    finally:
        release.set()
    held_answer = await first

    assert (confirmed.status_code, confirmed.json()["email_status"]) == (200, "sent")
    assert held_answer.status_code == 200
    assert [message.key for message in sender.sent] == [f"support-ticket-reply:{reply_id}:3"]
    async with committed.sessions() as session:
        [stored] = await replies_of(session, ticket.id)
    assert (stored.email_status, stored.send_attempts) == (ReplyEmailStatus.SENT, 3)


def test_a_sending_reply_must_outlive_its_dispatch_or_the_api_does_not_start() -> None:
    """`sending` older than the timeout is `unconfirmed` because no dispatch can still be alive:
    start limit + the adapter's cap (4 x RESEND_TIMEOUT_SECONDS) + the margin must fit inside it."""
    longest = START_LIMIT + 4 * make_settings().resend_timeout_seconds
    longest += make_settings().support_reply_dispatch_margin_seconds
    assert make_settings().support_reply_sending_timeout_seconds > longest  # the defaults
    assert make_settings(support_reply_sending_timeout_seconds=int(longest) + 1)
    for too_short in (int(longest), 1):
        with pytest.raises(ValidationError, match="SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS"):
            make_settings(support_reply_sending_timeout_seconds=too_short)
    with pytest.raises(ValidationError, match="SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS"):
        make_settings(support_reply_dispatch_start_limit_seconds=300)
    with pytest.raises(ValidationError, match="SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS"):
        make_settings(resend_timeout_seconds=60)  # a slower provider call needs a longer wait


def test_the_start_limit_and_the_margin_are_positive_settings_with_defaults() -> None:
    assert START_LIMIT == 30
    assert make_settings().support_reply_dispatch_margin_seconds == 60
    for name in (
        "support_reply_dispatch_start_limit_seconds",
        "support_reply_dispatch_margin_seconds",
    ):
        for bad in (0, -1):
            with pytest.raises(ValidationError, match=name):
                make_settings(**{name: bad})


# ---- A model of the state space: events in any order, invariants after every one ----


@dataclass
class ProviderLog:
    requested: list[str] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)


class FuzzProvider:
    """The email provider, as the model sees it: it records every key it is asked and every key it
    ACCEPTS (a message delivered), and checks, at the moment of each call, the two things that
    must never be true: the call is for an attempt that is no longer the newest, or it starts
    later than the start limit after its request began."""

    def __init__(
        self,
        rng: random.Random,
        clock: ProcessClock,
        current_attempt: Any,
        request_started: ContextVar[float | None],
        pause: Any,
    ) -> None:
        self.log = ProviderLog()
        self.violations: list[str] = []
        self.hold_next_call = False  # the next call is paused mid-flight: its answer is late
        self.in_flight = 0  # calls paused mid-flight right now
        self._pause = pause
        self._rng = rng
        self._clock = clock
        self._current_attempt = current_attempt
        self._request_started = request_started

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
        assert idempotency_key is not None
        self.log.requested.append(idempotency_key)
        attempt = int(idempotency_key.rsplit(":", 1)[1])
        newest = await self._current_attempt()
        if attempt != newest:
            self.violations.append(f"{idempotency_key} dispatched while attempt {newest} is newest")
        begun = self._request_started.get()
        if begun is not None and self._clock.now - begun > START_LIMIT:
            self.violations.append(
                f"{idempotency_key} dispatched {self._clock.now - begun:g}s late"
            )
        if self.hold_next_call:
            self.hold_next_call = False
            self.in_flight += 1
            await self._pause()
            self.in_flight -= 1
        outcome = self._rng.choice(
            ["accept"] * 5 + ["accept_but_answer_lost"] * 2 + ["refuse"] * 2 + ["error"]
        )
        if outcome in ("accept", "accept_but_answer_lost"):
            self.log.accepted.append(idempotency_key)
        if outcome == "accept_but_answer_lost":
            raise EmailUnavailableError
        if outcome == "refuse":
            raise EmailRefusedError
        if outcome == "error":
            raise EmailUnavailableError


FUZZ_SCENARIOS: Final = 60
FUZZ_EVENTS: Final = (
    "send",
    "resend",
    "confirm",
    "hold_next",
    "hold_in_provider",
    "release",
    "advance_clock",
    "age_database_clock",
    "jump_database_clock",
    "slow_database",
)


async def test_the_state_space_never_dispatches_a_key_twice_or_after_a_newer_attempt(
    app: FastAPI,
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Random sequences of events against the real service and database: a first send, resends
    (with and without the confirmation), a dispatch held after its claim commit and released
    later (a late answer), the process clock moving (a slow dispatch start), the claim's age by
    the database clock moving (timeout expiry, and clock skew of two days either way), and a
    database step that answers late. After every event, and at the end:

    - no key is ever asked of the provider twice, so at most one key per attempt is ever accepted;
    - no key is dispatched while a newer attempt exists (a late dispatch is dropped, not sent);
    - no dispatch starts later than the start limit after its request began;
    - every answer is a 200, 201 or 409; a stored `failed` was never accepted, and a stored
      `sent` was accepted."""
    staff, ticket = committed_world
    caplog.set_level(logging.INFO, logger="app.modules.support.replies")
    app.dependency_overrides[get_app_settings] = lambda: app.state.settings.model_copy(
        update={
            "support_reply_max_per_ticket": 1000,
            "support_reply_daily_limit_per_staff": 1000,
            "support_reply_daily_cap": 1000,
        }
    )
    clock = ProcessClock()
    use_process_clock(app, clock)
    request_started: ContextVar[float | None] = ContextVar("request_started", default=None)
    reply_ids: list[uuid.UUID] = []
    held: list[tuple[asyncio.Task[httpx.Response], asyncio.Event]] = []
    want_hold = [False]
    entered: list[asyncio.Event] = []
    slow_next = [False]

    async def current_attempt() -> int:
        """The attempt number of the scenario's reply (its newest one) as stored right now."""
        async with committed.sessions() as session:
            attempts = await session.scalar(
                select(SupportTicketReply.send_attempts)
                .where(SupportTicketReply.ticket_id == ticket.id)
                .order_by(SupportTicketReply.created_at.desc())
                .limit(1)
            )
        return int(attempts or 0)

    async def pause() -> None:
        """Holds the current request here until the model releases it."""
        release = asyncio.Event()
        task = asyncio.current_task()
        assert task is not None
        held.append((task, release))
        entered[0].set()
        await release.wait()

    rng = random.Random(797)  # noqa: S311 - reproducible test data, not secrets
    provider = FuzzProvider(rng, clock, current_attempt, request_started, pause)
    app.dependency_overrides[get_email_sender] = lambda: provider
    original_deliver = SupportReplyService._deliver

    async def maybe_hold(self: SupportReplyService, *args: Any, **kwargs: Any) -> Any:
        if want_hold[0]:
            want_hold[0] = False
            await pause()
        return await original_deliver(self, *args, **kwargs)

    async def slow_audit(self: AuditService, *args: object, **kwargs: object) -> None:
        if slow_next[0]:
            slow_next[0] = False
            clock.now += START_LIMIT + 1

    monkeypatch.setattr(SupportReplyService, "_deliver", maybe_hold)
    monkeypatch.setattr(AuditService, "record_staff_action", slow_audit)

    async def request(method_path: str, body: dict[str, Any] | None) -> httpx.Response:
        request_started.set(clock.now)
        response = await committed.client.post(method_path, json=body, headers=staff.headers)
        assert response.status_code in (200, 201, 409), response.text
        return response

    async def launch(path: str, body: dict[str, Any] | None) -> httpx.Response | None:
        """Runs a request; if its dispatch is held, returns None and keeps it in `held`."""
        entered[:] = [asyncio.Event()]
        task = asyncio.create_task(request(path, body))
        waiter = asyncio.create_task(entered[0].wait())
        await asyncio.wait({task, waiter}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        want_hold[0] = False
        return task.result() if task.done() else None

    async def finish_one() -> None:
        task, release = held.pop(rng.randrange(len(held)))
        release.set()
        assert (await asyncio.wait_for(task, 20)).status_code in (200, 201, 409)

    for scenario in range(FUZZ_SCENARIOS):
        created = False
        for _ in range(rng.randint(6, 14)):
            event = rng.choice(FUZZ_EVENTS)
            if event == "send" and not created:
                answer = await launch(reply_path(ticket.id), {"body": f"{REPLY} {scenario}"})
                if answer is None:
                    async with committed.sessions() as session:
                        rows = await replies_of(session, ticket.id)
                    reply_ids.append(rows[-1].id)
                else:
                    reply_ids.append(uuid.UUID(answer.json()["id"]))
                created = True
            elif not created:
                continue
            elif event in ("resend", "confirm"):
                body = {"confirm_may_duplicate": True} if event == "confirm" else None
                await launch(f"{reply_path(ticket.id)}/{reply_ids[-1]}/resend", body)
            elif event == "hold_next":
                want_hold[0] = True
            elif event == "hold_in_provider":
                provider.hold_next_call = True
            elif event == "release" and held:
                await finish_one()
            elif event == "advance_clock":
                # A call in flight lasts at most the adapter's cap (20 s): the clock never moves
                # past it while one is, or the model would break the physics it relies on.
                clock.now += rng.choice([1, 20] if provider.in_flight else [1, 20, 31, 301])
            elif event in ("age_database_clock", "jump_database_clock"):
                # Real time passing moves both clocks. A JUMP of the database's clock moves only
                # its own: backwards (a claim dated in the future) it is always safe; forwards,
                # while a dispatch is pending, it is the one thing the design cannot see, so the
                # model does not make it then (see the PR: a database clock step during the
                # <= 50 s life of a dispatch).
                if event == "age_database_clock":
                    seconds = rng.choice([20] if provider.in_flight else [20, 100, 301, 3_600])
                    clock.now += seconds
                else:
                    seconds = rng.choice([-172_800] if held else [-172_800, 172_800])
                async with committed.sessions() as session:
                    await session.execute(
                        update(SupportTicketReply)
                        .where(SupportTicketReply.id == reply_ids[-1])
                        .values(
                            claimed_at=SupportTicketReply.claimed_at - timedelta(seconds=seconds)
                        )
                    )
                    await session.commit()
            elif event == "slow_database":
                slow_next[0] = True
            assert provider.violations == []
            want_hold[0] = False
        while held:
            await finish_one()
        assert provider.violations == []
        if reply_ids and created:
            async with committed.sessions() as session:
                [stored] = [
                    r for r in await replies_of(session, ticket.id) if r.id == reply_ids[-1]
                ]
            final_key = f"support-ticket-reply:{stored.id}:{stored.send_attempts}"
            if stored.email_status is ReplyEmailStatus.SENT:
                assert final_key in provider.log.accepted
            if stored.email_status is ReplyEmailStatus.FAILED:
                assert final_key not in provider.log.accepted

    assert len(provider.log.requested) == len(set(provider.log.requested))  # one ask per key
    assert len(provider.log.accepted) == len(set(provider.log.accepted))  # one delivery per key
    # The run was not vacuous: it sent, it sent new attempts, and it met the two situations the
    # design is about (a dispatch too late to start, and a late answer of an older claim).
    assert len(provider.log.accepted) > FUZZ_SCENARIOS // 3
    assert any(key.endswith(":3") for key in provider.log.requested)
    assert "support_reply_dispatch_not_started" in caplog.messages
    assert provider.log.accepted  # (a late answer of an older claim is in the CAS tests)
